"""Seed Amazon DynamoDB ResumeTable from data/resume.json.

Supports both online seeding (against AWS DynamoDB or a local endpoint such as
DynamoDB Local / LocalStack) and offline normalization (`--offline`), which
writes the flattened DynamoDB item records to `data/dynamodb_records.json`.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_INPUT_PATH = PROJECT_ROOT / "data" / "resume.json"
DEFAULT_OUTPUT_PATH = PROJECT_ROOT / "data" / "dynamodb_records.json"
DEFAULT_TABLE_NAME = os.environ.get("RESUME_TABLE_NAME", "ResumeTable")


def load_resume_data(input_path: Path) -> dict[str, Any]:
    """Load and validate the top-level structure of resume.json."""
    with input_path.open("r", encoding="utf-8") as fh:
        data = json.load(fh)

    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object in {input_path}, got {type(data).__name__}")

    required_sections = ("personal_info", "experience", "education", "skills")
    missing = [key for key in required_sections if key not in data]
    if missing:
        raise ValueError(f"Missing required resume sections: {', '.join(missing)}")

    return data


def flatten_resume_records(resume: dict[str, Any]) -> list[dict[str, Any]]:
    """Flatten resume JSON into DynamoDB items keyed by (section, item_id)."""
    records: list[dict[str, Any]] = []

    personal_info = resume.get("personal_info", {})
    if not isinstance(personal_info, dict):
        raise ValueError("'personal_info' must be a JSON object")
    records.append(
        {
            "section": "INFO",
            "item_id": "profile",
            **personal_info,
        }
    )

    experience = resume.get("experience", [])
    if not isinstance(experience, list):
        raise ValueError("'experience' must be a list of role objects")
    for idx, role in enumerate(experience, start=1):
        if not isinstance(role, dict):
            raise ValueError(f"'experience[{idx - 1}]' must be a JSON object")
        records.append(
            {
                "section": "EXPERIENCE",
                "item_id": f"job_{idx}",
                "sort_order": idx,
                **role,
            }
        )

    education = resume.get("education", [])
    edu_items = [education] if isinstance(education, dict) else education
    if not isinstance(edu_items, list):
        raise ValueError("'education' must be a JSON object or list of objects")
    for idx, edu in enumerate(edu_items, start=1):
        if not isinstance(edu, dict):
            raise ValueError(f"'education[{idx - 1}]' must be a JSON object")
        records.append(
            {
                "section": "EDUCATION",
                "item_id": f"edu_{idx}",
                "sort_order": idx,
                **edu,
            }
        )

    skills = resume.get("skills", {})
    if not isinstance(skills, dict):
        raise ValueError("'skills' must be a JSON object")
    records.append(
        {
            "section": "SKILLS",
            "item_id": "tech_skills",
            **skills,
        }
    )

    return records


def ensure_table_exists(dynamodb_resource: Any, table_name: str) -> Any:
    """Create the DynamoDB ResumeTable if it does not already exist."""
    from botocore.exceptions import ClientError

    client = dynamodb_resource.meta.client
    try:
        client.describe_table(TableName=table_name)
        print(f"DynamoDB table '{table_name}' already exists.")
        return dynamodb_resource.Table(table_name)
    except ClientError as exc:
        error_code = exc.response.get("Error", {}).get("Code")
        if error_code != "ResourceNotFoundException":
            raise

    print(f"Creating DynamoDB table '{table_name}' (PK: section, SK: item_id)...")
    table = dynamodb_resource.create_table(
        TableName=table_name,
        KeySchema=[
            {"AttributeName": "section", "KeyType": "HASH"},
            {"AttributeName": "item_id", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "section", "AttributeType": "S"},
            {"AttributeName": "item_id", "AttributeType": "S"},
        ],
        BillingMode="PAY_PER_REQUEST",
    )
    table.wait_until_exists()
    print(f"DynamoDB table '{table_name}' is active.")
    return table


def batch_write_records(table: Any, records: list[dict[str, Any]]) -> int:
    """Batch-write all flattened resume records to the target DynamoDB table."""
    written = 0
    with table.batch_writer() as batch:
        for record in records:
            batch.put_item(Item=record)
            written += 1
    return written


def write_offline_backup(output_path: Path, table_name: str, records: list[dict[str, Any]]) -> None:
    """Write normalized DynamoDB records to a local JSON backup file."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "table_name": table_name,
        "key_schema": {
            "partition_key": {"name": "section", "type": "S"},
            "sort_key": {"name": "item_id", "type": "S"},
        },
        "item_count": len(records),
        "items": records,
    }
    with output_path.open("w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2)
        fh.write("\n")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(
        description="Flatten resume.json and seed Amazon DynamoDB (or export offline backup)."
    )
    parser.add_argument(
        "--input",
        type=Path,
        default=DEFAULT_INPUT_PATH,
        help=f"Path to source resume JSON (default: {DEFAULT_INPUT_PATH})",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT_PATH,
        help=f"Path to offline backup JSON (default: {DEFAULT_OUTPUT_PATH})",
    )
    parser.add_argument(
        "--table-name",
        default=DEFAULT_TABLE_NAME,
        help=f"DynamoDB table name (default: {DEFAULT_TABLE_NAME})",
    )
    parser.add_argument(
        "--region",
        default=os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or "us-east-1",
        help="AWS region for DynamoDB client (default: us-east-1)",
    )
    parser.add_argument(
        "--endpoint-url",
        default=os.environ.get("DYNAMODB_ENDPOINT_URL"),
        help="Optional custom DynamoDB endpoint URL (e.g. http://localhost:8000 for DynamoDB Local)",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Run in offline mode: skip DynamoDB calls and write normalized records to --output.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Entry point for seeding DynamoDB or generating offline records."""
    args = parse_args(argv)
    resume = load_resume_data(args.input)
    records = flatten_resume_records(resume)

    if args.offline:
        write_offline_backup(args.output, args.table_name, records)
        print(
            f"[OFFLINE] Normalized {len(records)} records for table '{args.table_name}' "
            f"and wrote backup to {args.output}"
        )
        return 0

    try:
        import boto3
    except ImportError as exc:
        raise RuntimeError(
            "boto3 is required for online DynamoDB seeding. Install dependencies with "
            "`pip install -r requirements.txt` or run with `--offline`."
        ) from exc

    resource_kwargs: dict[str, Any] = {"region_name": args.region}
    if args.endpoint_url:
        resource_kwargs["endpoint_url"] = args.endpoint_url

    dynamodb_resource = boto3.resource("dynamodb", **resource_kwargs)
    table = ensure_table_exists(dynamodb_resource, args.table_name)
    written = batch_write_records(table, records)
    print(f"[ONLINE] Successfully batch-wrote {written} items to DynamoDB table '{args.table_name}'.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
