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
            response = responses.get(key, (500, {}, None))
            status, headers, body = response() if callable(response) else response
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
            "GITHUB_SERVER_URL": "https://github.com",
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


@pytest.mark.parametrize("new_tag", [None, "pr-42", "20260101-1200"])
def test_last_version_fallback_rechecks_entire_package(github_api, new_tag):
    url, responses, calls = github_api
    package = VERSIONS.removesuffix("/versions")
    pr_version = {"id": 23, "metadata": {"container": {"tags": ["pr-42"]}}}
    new_versions = [] if new_tag is None else [{"id": 24, "metadata": {"container": {"tags": [new_tag]}}}]
    responses["GET", PR] = (200, {}, {"state": "closed"})
    pages = iter([[pr_version], [pr_version, *new_versions]])
    responses["GET", VERSIONS] = lambda: (200, {}, next(pages))
    responses["DELETE", f"{VERSIONS}/23"] = (
        400, {}, {"message": "Cannot delete the last version of a package."},
    )
    responses["DELETE", package] = (204, {}, None)

    result = registry_decision(url, "")

    assert "Cannot delete the last version of a package." in result.stderr
    assert calls[:4] == [
        ("GET", PR), ("GET", VERSIONS), ("DELETE", f"{VERSIONS}/23"), ("GET", VERSIONS),
    ]
    if new_tag == "20260101-1200":
        assert result.returncode != 0
        assert calls[4:] == []
    else:
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == "false"
        assert calls[4:] == [("DELETE", package)]


def test_unrelated_api_error_logs_response_body_and_does_not_delete_package(github_api):
    url, responses, calls = github_api
    responses["GET", PR] = (200, {}, {"state": "closed"})
    responses["GET", VERSIONS] = (
        200, {}, [{"id": 23, "metadata": {"container": {"tags": ["pr-42"]}}}],
    )
    responses["DELETE", f"{VERSIONS}/23"] = (
        400, {}, {"message": "Package version is protected."},
    )

    result = registry_decision(url, "")

    assert result.returncode != 0
    assert "Package version is protected." in result.stderr
    assert calls == [("GET", PR), ("GET", VERSIONS), ("DELETE", f"{VERSIONS}/23")]


def test_cleanup_removes_only_untagged_versions_attributable_to_this_pr(github_api, monkeypatch, tmp_path):
    url, responses, calls = github_api
    digests = [f"sha256:{digit * 64}" for digit in "abcd"]
    source = "https://github.com/brettski74/TallyBadger"
    configs = {
        f"docker://ghcr.io/brettski74/tallybadger@{digest}": {
            "config": {
                "Labels": {"org.opencontainers.image.source": image_source},
                "Env": [f"TALLYBADGER_RELEASE={release}"],
            },
        }
        for digest, image_source, release in zip(
            digests[:3], [source, source, "https://github.com/other/TallyBadger"],
            ["pr-42", "pr-420", "pr-42"], strict=True,
        )
    }
    skopeo = tmp_path / "skopeo"
    skopeo.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        "assert sys.argv[1:3] == ['inspect', '--config']\n"
        "print(json.dumps(json.loads(os.environ['TEST_IMAGE_CONFIGS'])[sys.argv[3]]))\n",
        encoding="utf-8",
    )
    skopeo.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("TEST_IMAGE_CONFIGS", json.dumps(configs))
    responses["GET", PR] = (200, {}, {"state": "closed"})
    responses["GET", VERSIONS] = (
        200, {}, [
            {"id": index, "name": digest, "metadata": {"container": {"tags": []}}}
            for index, digest in enumerate(digests, start=20)
        ] + [{"id": 24, "metadata": {"container": {"tags": ["pr-42"]}}}],
    )
    for version_id in (20, 24):
        responses["DELETE", f"{VERSIONS}/{version_id}"] = (204, {}, None)

    result = registry_decision(url, "")

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "false"
    assert calls[:2] == [("GET", PR), ("GET", VERSIONS)]
    assert sorted(calls[2:]) == [("DELETE", f"{VERSIONS}/20"), ("DELETE", f"{VERSIONS}/24")]
