"""AWS Lambda backend for the Serverless Resume REST API.

Handles API Gateway Proxy Integration events for resume endpoints, querying
Amazon DynamoDB (`ResumeTable`) with a resilient fallback to `data/resume.json`
when AWS credentials or a DynamoDB connection are unavailable.
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
import json
import logging
import os
from pathlib import Path
from typing import Any

import boto3
from boto3.dynamodb.conditions import Key
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

logger = logging.getLogger(__name__)
if not logger.handlers:
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))

DEFAULT_TABLE_NAME = "ResumeTable"
SUPPORTED_ENDPOINTS = (
    "GET /resume",
    "GET /info",
    "GET /experience",
    "GET /education",
    "GET /skills",
    "GET /health",
)

CORS_HEADERS: dict[str, str] = {
    "Content-Type": "application/json",
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Headers": "Content-Type,X-Amz-Date,Authorization,X-Api-Key,X-Amz-Security-Token",
    "Access-Control-Allow-Methods": "GET,OPTIONS",
}

METADATA_KEYS = frozenset({"section", "item_id", "sort_order"})


def _json_default(value: Any) -> Any:
    """Serialize DynamoDB Decimal values into native Python ints or floats."""
    if isinstance(value, Decimal):
        return int(value) if value % 1 == 0 else float(value)
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def build_response(status_code: int, body: Any) -> dict[str, Any]:
    """Build a standardized API Gateway Proxy Integration response with CORS headers."""
    return {
        "statusCode": status_code,
        "headers": dict(CORS_HEADERS),
        "body": json.dumps(body, default=_json_default),
    }


def _resolve_resume_json_path() -> Path:
    """Locate the local resume.json fallback file across Lambda and repo layouts."""
    env_path = os.environ.get("RESUME_DATA_PATH")
    if env_path:
        return Path(env_path)

    base_dir = Path(__file__).resolve().parent
    candidates = (
        base_dir.parent / "data" / "resume.json",
        base_dir / "data" / "resume.json",
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return candidates[0]


def load_local_resume() -> dict[str, Any]:
    """Load resume data from the local data/resume.json fallback."""
    resume_path = _resolve_resume_json_path()
    with resume_path.open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object in {resume_path}")
    return data


def _get_table_name() -> str:
    return os.environ.get("TABLE_NAME") or os.environ.get("RESUME_TABLE_NAME") or DEFAULT_TABLE_NAME


def _get_dynamodb_table() -> Any:
    """Create a boto3 DynamoDB Table resource for ResumeTable."""
    table_name = _get_table_name()
    region = os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or "us-east-1"
    endpoint_url = os.environ.get("DYNAMODB_ENDPOINT_URL")

    # Avoid waiting on EC2 IMDS timeouts when running outside AWS without credentials.
    if "AWS_LAMBDA_FUNCTION_NAME" not in os.environ and "AWS_EXECUTION_ENV" not in os.environ:
        os.environ.setdefault("AWS_EC2_METADATA_DISABLED", "true")

    resource_kwargs: dict[str, Any] = {
        "region_name": region,
        "config": Config(connect_timeout=2, read_timeout=3, retries={"max_attempts": 1}),
    }
    if endpoint_url:
        resource_kwargs["endpoint_url"] = endpoint_url

    dynamodb = boto3.resource("dynamodb", **resource_kwargs)
    return dynamodb.Table(table_name)


def _strip_metadata(item: dict[str, Any]) -> dict[str, Any]:
    """Remove internal DynamoDB primary-key and sort-order attributes."""
    return {k: v for k, v in item.items() if k not in METADATA_KEYS}


def _sort_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Order list-based DynamoDB items consistently by sort_order then item_id."""
    return sorted(
        items,
        key=lambda item: (
            int(item["sort_order"]) if "sort_order" in item else 0,
            str(item.get("item_id", "")),
        ),
    )


def _query_section_from_dynamodb(section: str) -> list[dict[str, Any]]:
    """Query DynamoDB ResumeTable for all items belonging to a partition key."""
    table = _get_dynamodb_table()
    items: list[dict[str, Any]] = []
    query_kwargs: dict[str, Any] = {
        "KeyConditionExpression": Key("section").eq(section),
    }

    while True:
        response = table.query(**query_kwargs)
        items.extend(response.get("Items", []))
        last_evaluated_key = response.get("LastEvaluatedKey")
        if not last_evaluated_key:
            break
        query_kwargs["ExclusiveStartKey"] = last_evaluated_key

    return [_strip_metadata(item) for item in _sort_items(items)]


def _scan_all_from_dynamodb() -> dict[str, Any]:
    """Scan DynamoDB ResumeTable and assemble the full resume dictionary."""
    table = _get_dynamodb_table()
    raw_items: list[dict[str, Any]] = []
    scan_kwargs: dict[str, Any] = {}

    while True:
        response = table.scan(**scan_kwargs)
        raw_items.extend(response.get("Items", []))
        last_evaluated_key = response.get("LastEvaluatedKey")
        if not last_evaluated_key:
            break
        scan_kwargs["ExclusiveStartKey"] = last_evaluated_key

    grouped: dict[str, list[dict[str, Any]]] = {
        "INFO": [],
        "EXPERIENCE": [],
        "EDUCATION": [],
        "SKILLS": [],
    }
    for item in raw_items:
        section = item.get("section")
        if section in grouped:
            grouped[section].append(item)

    info_items = _sort_items(grouped["INFO"])
    skills_items = _sort_items(grouped["SKILLS"])
    return {
        "personal_info": _strip_metadata(info_items[0]) if info_items else {},
        "experience": [_strip_metadata(i) for i in _sort_items(grouped["EXPERIENCE"])],
        "education": [_strip_metadata(i) for i in _sort_items(grouped["EDUCATION"])],
        "skills": _strip_metadata(skills_items[0]) if skills_items else {},
    }


def fetch_resume_payload() -> dict[str, Any]:
    """Fetch the complete resume from DynamoDB, falling back to local JSON on failure."""
    try:
        return _scan_all_from_dynamodb()
    except (BotoCoreError, ClientError) as exc:
        logger.warning("DynamoDB unavailable for full resume (%s); falling back to local JSON.", exc)
        return load_local_resume()


def fetch_section_payload(section: str, json_key: str, single_item: bool = False) -> Any:
    """Fetch a single resume section from DynamoDB, falling back to local JSON on failure."""
    try:
        items = _query_section_from_dynamodb(section)
        if single_item:
            return items[0] if items else {}
        return items
    except (BotoCoreError, ClientError) as exc:
        logger.warning(
            "DynamoDB unavailable for section '%s' (%s); falling back to local JSON.",
            section,
            exc,
        )
        resume = load_local_resume()
        return resume.get(json_key, {} if single_item else [])


def _check_health() -> dict[str, Any]:
    """Report service health and active data backend (DynamoDB vs local JSON fallback)."""
    table_name = _get_table_name()
    data_source = "dynamodb"
    try:
        table = _get_dynamodb_table()
        table.query(KeyConditionExpression=Key("section").eq("INFO"), Limit=1)
    except (BotoCoreError, ClientError) as exc:
        logger.info("Health check using local JSON fallback (%s).", exc)
        data_source = "local_json"

    return {
        "status": "healthy",
        "service": "serverless-resume-api",
        "table_name": table_name,
        "data_source": data_source,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


def _extract_method_and_path(event: dict[str, Any]) -> tuple[str, str]:
    """Normalize HTTP method and path from API Gateway REST or HTTP API events."""
    method = (
        event.get("httpMethod")
        or event.get("requestContext", {}).get("http", {}).get("method")
        or "GET"
    ).upper()
    raw_path = event.get("path") or event.get("rawPath") or "/"
    normalized_path = "/" + raw_path.strip("/") if raw_path.strip("/") else "/"
    return method, normalized_path


def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """Unified AWS Lambda entry point for API Gateway Proxy Integration."""
    del context  # Unused, kept for standard AWS Lambda signature.
    try:
        if not isinstance(event, dict):
            return build_response(400, {"error": "Bad Request", "message": "Event payload must be a JSON object."})

        method, path = _extract_method_and_path(event)

        if method == "OPTIONS":
            return build_response(204, {})

        route_handlers = {
            "/resume": fetch_resume_payload,
            "/info": lambda: fetch_section_payload("INFO", "personal_info", single_item=True),
            "/experience": lambda: fetch_section_payload("EXPERIENCE", "experience", single_item=False),
            "/education": lambda: fetch_section_payload("EDUCATION", "education", single_item=False),
            "/skills": lambda: fetch_section_payload("SKILLS", "skills", single_item=True),
            "/health": _check_health,
        }

        if path not in route_handlers:
            return build_response(
                404,
                {
                    "error": "Not Found",
                    "message": f"Route '{method} {path}' not found.",
                    "supported_endpoints": list(SUPPORTED_ENDPOINTS),
                },
            )

        if method != "GET":
            return build_response(
                405,
                {
                    "error": "Method Not Allowed",
                    "message": f"Method '{method}' is not allowed for '{path}'. Use GET.",
                },
            )

        payload = route_handlers[path]()
        return build_response(200, payload)

    except Exception as exc:  # noqa: BLE001
        logger.exception("Unhandled error processing Lambda event: %s", exc)
        return build_response(
            500,
            {
                "error": "Internal Server Error",
                "message": "An unexpected error occurred while processing the request.",
            },
        )


if __name__ == "__main__":
    sample_events = [
        {"httpMethod": "GET", "path": "/info"},
        {"httpMethod": "GET", "path": "/skills"},
    ]
    for sample_event in sample_events:
        print(f"\n=== Simulated API Gateway Event: {sample_event['httpMethod']} {sample_event['path']} ===")
        result = lambda_handler(sample_event, None)
        print(json.dumps(result, indent=2))
