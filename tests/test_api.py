"""Pytest integration test suite for the Serverless Resume REST API local emulator."""

from __future__ import annotations

from pathlib import Path
import socket
import sys
import threading
import time
from typing import Iterator

import pytest
import requests
import uvicorn

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from local_server import DEFAULT_API_KEY, create_app  # noqa: E402


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture(scope="module")
def http_session() -> Iterator[requests.Session]:
    """HTTP session configured for direct loopback calls without env proxy interference."""
    session = requests.Session()
    session.trust_env = False
    try:
        yield session
    finally:
        session.close()


@pytest.fixture(scope="module")
def api_server(http_session: requests.Session) -> Iterator[tuple[str, str]]:
    """Start local_server in a background thread for the duration of the test module."""
    port = _find_free_port()
    app = create_app(expected_api_key=DEFAULT_API_KEY)
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)

    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    base_url = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        try:
            resp = http_session.get(f"{base_url}/health", timeout=1.0)
            if resp.status_code == 200:
                break
        except requests.RequestException:
            time.sleep(0.05)
    else:
        server.should_exit = True
        thread.join(timeout=3.0)
        pytest.fail("Timed out waiting for local_server to become ready.")

    try:
        yield base_url, DEFAULT_API_KEY
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)


def test_health_check_public_without_api_key(
    api_server: tuple[str, str], http_session: requests.Session
) -> None:
    """Test 1: Health check returns 200 without API key (public)."""
    base_url, _ = api_server
    response = http_session.get(f"{base_url}/health", timeout=5.0)

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "healthy"
    assert payload["service"] == "serverless-resume-api"
    assert response.headers.get("Access-Control-Allow-Origin") == "*"


def test_info_without_api_key_returns_403(
    api_server: tuple[str, str], http_session: requests.Session
) -> None:
    """Test 2: Request without x-api-key to /info returns 403 Forbidden."""
    base_url, _ = api_server
    missing_key_resp = http_session.get(f"{base_url}/info", timeout=5.0)
    assert missing_key_resp.status_code == 403
    assert missing_key_resp.json() == {"message": "Forbidden - Missing or invalid API key"}

    wrong_key_resp = http_session.get(
        f"{base_url}/info",
        headers={"x-api-key": "invalid-key"},
        timeout=5.0,
    )
    assert wrong_key_resp.status_code == 403
    assert wrong_key_resp.json() == {"message": "Forbidden - Missing or invalid API key"}


def test_authenticated_endpoints_return_200_and_valid_json(
    api_server: tuple[str, str], http_session: requests.Session
) -> None:
    """Test 3: Valid x-api-key to /info, /experience, /skills, and /resume returns 200 + JSON."""
    base_url, api_key = api_server
    headers = {"x-api-key": api_key}

    info_resp = http_session.get(f"{base_url}/info", headers=headers, timeout=5.0)
    assert info_resp.status_code == 200
    info_data = info_resp.json()
    assert isinstance(info_data, dict)
    for field in ("name", "title", "email", "location", "linkedin", "github", "summary"):
        assert field in info_data and info_data[field]

    exp_resp = http_session.get(f"{base_url}/experience", headers=headers, timeout=5.0)
    assert exp_resp.status_code == 200
    exp_data = exp_resp.json()
    assert isinstance(exp_data, list) and len(exp_data) > 0
    assert {"company", "role", "dates", "highlights"}.issubset(exp_data[0].keys())

    skills_resp = http_session.get(f"{base_url}/skills", headers=headers, timeout=5.0)
    assert skills_resp.status_code == 200
    skills_data = skills_resp.json()
    assert isinstance(skills_data, dict)
    for category in ("languages", "cloud", "frameworks", "certifications"):
        assert category in skills_data and isinstance(skills_data[category], list)

    resume_resp = http_session.get(f"{base_url}/resume", headers=headers, timeout=5.0)
    assert resume_resp.status_code == 200
    resume_data = resume_resp.json()
    assert isinstance(resume_data, dict)
    assert {"personal_info", "experience", "education", "skills"}.issubset(resume_data.keys())


def test_nonexistent_route_returns_404(
    api_server: tuple[str, str], http_session: requests.Session
) -> None:
    """Test 4: Request to non-existent route returns 404."""
    base_url, api_key = api_server
    response = http_session.get(
        f"{base_url}/does-not-exist",
        headers={"x-api-key": api_key},
        timeout=5.0,
    )

    assert response.status_code == 404
    payload = response.json()
    assert payload["error"] == "Not Found"
