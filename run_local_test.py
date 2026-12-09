"""One-click local end-to-end verification runner for the Serverless Resume REST API.

Starts `local_server.py` in a background process, exercises all endpoints
(including unauthenticated/authenticated/404 scenarios), prints formatted color
output of the returned resume data, and cleanly terminates the server.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
from typing import Any

import requests

PROJECT_ROOT = Path(__file__).resolve().parent
SERVER_SCRIPT = PROJECT_ROOT / "local_server.py"
API_KEY = os.environ.get("LOCAL_API_KEY", "test-dev-key-12345")

# Enable ANSI escape sequence processing on Windows consoles when available.
if os.name == "nt":
    os.system("")


class Color:
    CYAN = "\033[96m"
    GREEN = "\033[92m"
    YELLOW = "\033[93m"
    RED = "\033[91m"
    MAGENTA = "\033[95m"
    BOLD = "\033[1m"
    DIM = "\033[2m"
    RESET = "\033[0m"


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_for_server(session: requests.Session, base_url: str, timeout_sec: float = 12.0) -> None:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        try:
            resp = session.get(f"{base_url}/health", timeout=1.0)
            if resp.status_code == 200:
                return
        except requests.RequestException:
            time.sleep(0.1)
    raise RuntimeError(f"Local server at {base_url} failed to become ready within {timeout_sec}s")


def _print_result(label: str, method: str, path: str, resp: requests.Response, expected_status: int) -> bool:
    passed = resp.status_code == expected_status
    status_color = Color.GREEN if passed else Color.RED
    badge = "PASS" if passed else "FAIL"

    print(
        f"\n{Color.BOLD}{status_color}[{badge}]{Color.RESET} "
        f"{Color.CYAN}{method} {path}{Color.RESET} "
        f"{Color.DIM}({label}){Color.RESET} -> "
        f"{status_color}HTTP {resp.status_code}{Color.RESET} (expected {expected_status})"
    )

    try:
        parsed: Any = resp.json()
        formatted = json.dumps(parsed, indent=2)
    except ValueError:
        formatted = resp.text

    print(f"{Color.YELLOW}{formatted}{Color.RESET}")
    return passed


def main() -> int:
    port = _find_free_port()
    base_url = f"http://127.0.0.1:{port}"
    print(f"{Color.BOLD}{Color.MAGENTA}Starting local API Gateway + Lambda emulator on {base_url}...{Color.RESET}")

    server_proc = subprocess.Popen(
        [sys.executable, str(SERVER_SCRIPT), "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(PROJECT_ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )

    all_passed = True
    session = requests.Session()
    session.trust_env = False
    try:
        _wait_for_server(session, base_url)
        print(f"{Color.GREEN}Server is ready. Running endpoint checks...{Color.RESET}")

        checks: list[tuple[str, str, str, dict[str, str], int]] = [
            ("Public health check", "GET", "/health", {}, 200),
            ("Missing API key rejection", "GET", "/info", {}, 403),
            ("Personal info", "GET", "/info", {"x-api-key": API_KEY}, 200),
            ("Work experience", "GET", "/experience", {"x-api-key": API_KEY}, 200),
            ("Education history", "GET", "/education", {"x-api-key": API_KEY}, 200),
            ("Technical skills", "GET", "/skills", {"x-api-key": API_KEY}, 200),
            ("Full resume payload", "GET", "/resume", {"x-api-key": API_KEY}, 200),
            ("Invalid route 404", "GET", "/nonexistent", {"x-api-key": API_KEY}, 404),
        ]

        for label, method, path, headers, expected_status in checks:
            resp = session.request(method, f"{base_url}{path}", headers=headers, timeout=5.0)
            if not _print_result(label, method, path, resp, expected_status):
                all_passed = False

    finally:
        session.close()
        print(f"\n{Color.MAGENTA}Stopping local emulator server...{Color.RESET}")
        server_proc.terminate()
        try:
            server_proc.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
            server_proc.kill()
            server_proc.wait(timeout=5.0)

    if all_passed:
        print(f"{Color.BOLD}{Color.GREEN}All local API checks passed!{Color.RESET}")
        return 0

    print(f"{Color.BOLD}{Color.RED}One or more local API checks failed.{Color.RESET}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
