"""Local AWS API Gateway + Lambda emulator powered by FastAPI and Uvicorn.

Enforces `x-api-key` authentication (with `/health` exposed as a public endpoint),
translates HTTP requests into API Gateway Proxy Integration events, and dispatches
them directly to `lambda/app.lambda_handler`.
"""

from __future__ import annotations

import argparse
import importlib.util
import os
from pathlib import Path
from typing import Any, Callable

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
import uvicorn

PROJECT_ROOT = Path(__file__).resolve().parent
LAMBDA_APP_PATH = PROJECT_ROOT / "lambda" / "app.py"
DEFAULT_API_KEY = os.environ.get("LOCAL_API_KEY", "test-dev-key-12345")
PUBLIC_PATHS = frozenset({"/health"})


def _load_lambda_handler() -> Callable[[dict[str, Any], Any], dict[str, Any]]:
    """Dynamically load lambda_handler from lambda/app.py (`lambda` is a reserved keyword)."""
    spec = importlib.util.spec_from_file_location("resume_lambda_app", LAMBDA_APP_PATH)
    if spec is None or spec.loader is None:
        raise ImportError(f"Unable to load Lambda module from {LAMBDA_APP_PATH}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.lambda_handler


lambda_handler = _load_lambda_handler()


def create_app(expected_api_key: str = DEFAULT_API_KEY) -> FastAPI:
    """Create and configure the FastAPI API Gateway emulation application."""
    api = FastAPI(
        title="Serverless Resume API (Local Emulator)",
        description="Local API Gateway + AWS Lambda proxy emulator for Serverless Resume REST API.",
        version="1.0.0",
    )

    @api.api_route(
        "/{full_path:path}",
        methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"],
    )
    async def gateway_proxy(request: Request, full_path: str) -> Response:
        normalized_path = "/" + full_path.strip("/") if full_path.strip("/") else "/"
        method = request.method.upper()

        if method != "OPTIONS" and normalized_path not in PUBLIC_PATHS:
            provided_key = request.headers.get("x-api-key")
            if not provided_key or provided_key != expected_api_key:
                return JSONResponse(
                    status_code=403,
                    content={"message": "Forbidden - Missing or invalid API key"},
                    headers={"Access-Control-Allow-Origin": "*"},
                )

        body_bytes = await request.body()
        body_text = body_bytes.decode("utf-8") if body_bytes else None
        query_params = dict(request.query_params) if request.query_params else None

        apigw_event: dict[str, Any] = {
            "resource": normalized_path,
            "path": normalized_path,
            "httpMethod": method,
            "headers": dict(request.headers),
            "queryStringParameters": query_params,
            "pathParameters": None,
            "body": body_text,
            "isBase64Encoded": False,
            "requestContext": {
                "stage": "Prod",
                "httpMethod": method,
                "path": normalized_path,
            },
        }

        lambda_response = lambda_handler(apigw_event, None)
        status_code = int(lambda_response.get("statusCode", 500))
        headers = {
            str(k): str(v)
            for k, v in (lambda_response.get("headers") or {}).items()
            if str(k).lower() != "content-length"
        }
        response_body = lambda_response.get("body", "")

        return Response(
            content=response_body,
            status_code=status_code,
            headers=headers,
            media_type=headers.get("Content-Type", "application/json"),
        )

    return api


app = create_app()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run local API Gateway + Lambda emulator.")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8000, help="Bind port (default: 8000)")
    return parser.parse_args()


if __name__ == "__main__":
    cli_args = parse_args()
    uvicorn.run(app, host=cli_args.host, port=cli_args.port, log_level="info")
