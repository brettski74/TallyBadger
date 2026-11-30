import json
import os
import subprocess
import sys
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "pr_image_registry.py"
PR = "/repos/brettski74/TallyBadger/pulls/42"
VERSIONS = "/users/brettski74/packages/container/tallybadger/versions"


@pytest.fixture
def github_api() -> Iterator[tuple[str, dict, list]]:
    responses = {}
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def respond(self) -> None:
            key = (self.command, self.path)
            calls.append(key)
            status, headers, body = responses.get(key, (500, {}, None))
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.end_headers()
            if body is not None:
                self.wfile.write(json.dumps(body).encode())

        do_GET = respond
        do_DELETE = respond

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", responses, calls
        finally:
            server.shutdown()
            thread.join()


def registry_decision(api_url: str, head: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), "42", head],
        env={
            **os.environ,
            "GITHUB_API_URL": api_url,
            "GITHUB_REPOSITORY": "brettski74/TallyBadger",
            "GH_TOKEN": "test-token",
        },
        capture_output=True,
        text=True,
        timeout=5,
    )


@pytest.mark.parametrize(("build_head", "publish"), [("current", "true"), ("old", "false"), ("", "false")])
def test_only_current_open_pr_build_can_publish(github_api, build_head, publish):
    url, responses, calls = github_api
    responses["GET", PR] = (200, {}, {"state": "open", "head": {"sha": "current"}})

    result = registry_decision(url, build_head)

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == publish
    assert calls == [("GET", PR)]


def test_closed_pr_removes_only_its_tag_even_when_previous_build_finishes(github_api):
    url, responses, calls = github_api
    next_page = f"{VERSIONS}?page=2"
    responses["GET", PR] = (200, {}, {"state": "closed"})
    responses["GET", VERSIONS] = (
        200,
        {"Link": f'<{url}{next_page}>; rel="next"'},
        [
            {"id": 21, "metadata": {"container": {"tags": ["20260101-1200"]}}},
            {"id": 22, "metadata": {"container": {"tags": ["pr-420"]}}},
        ],
    )
    responses["GET", next_page] = (
        200, {}, [{"id": 23, "metadata": {"container": {"tags": ["pr-42"]}}}],
    )
    responses["DELETE", f"{VERSIONS}/23"] = (204, {}, None)

    result = registry_decision(url, "previous-build")

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "false"
    assert calls == [
        ("GET", PR),
        ("GET", VERSIONS),
        ("GET", next_page),
        ("DELETE", f"{VERSIONS}/23"),
    ]


def test_cleanup_never_deletes_a_version_shared_with_a_release(github_api):
    url, responses, calls = github_api
    responses["GET", PR] = (200, {}, {"state": "closed"})
    responses["GET", VERSIONS] = (
        200, {}, [{"id": 23, "metadata": {"container": {"tags": ["pr-42", "20260101-1200"]}}}],
    )

    result = registry_decision(url, "")

    assert result.returncode != 0
    assert "shares a package version" in result.stderr
    assert calls == [("GET", PR), ("GET", VERSIONS)]


def test_cleanup_is_a_noop_if_no_pr_image_has_been_published(github_api):
    url, responses, calls = github_api
    responses["GET", PR] = (200, {}, {"state": "closed"})
    responses["GET", VERSIONS] = (404, {}, None)

    result = registry_decision(url, "")

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "false"
    assert calls == [("GET", PR), ("GET", VERSIONS)]
