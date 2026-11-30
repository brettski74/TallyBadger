import json
import os
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check_release_ci.py"
REPO = "brettski74/TallyBadger"
MAIN = f"/repos/{REPO}/branches/main"
CI = f"/repos/{REPO}/actions/workflows/ci.yml/runs?branch=main&event=push&per_page=1"
GREEN = {"head_sha": "current", "status": "completed", "conclusion": "success"}


@pytest.mark.parametrize(
    ("main_sha", "runs", "error"),
    [
        ("current", [GREEN], None),
        ("current", [{**GREEN, "conclusion": "failure"}, GREEN], "failure"),
        ("current", [{**GREEN, "status": "queued", "conclusion": None}], "queued"),
        ("current", [{**GREEN, "head_sha": "older"}], "older"),
        ("current", [], "No push CI run"),
        ("newer", [GREEN], "newer"),
    ],
    ids=["green", "red-latest", "pending", "stale-ci", "missing-ci", "main-moved"],
)
def test_release_requires_latest_green_ci_for_current_main(main_sha, runs, error):
    responses = {MAIN: {"commit": {"sha": main_sha}}, CI: {"workflow_runs": runs}}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path not in responses:
                self.send_error(404)
                return
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(responses[self.path]).encode())

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            result = subprocess.run(
                [sys.executable, str(SCRIPT), "current"],
                env={
                    **os.environ,
                    "GITHUB_API_URL": f"http://127.0.0.1:{server.server_port}",
                    "GITHUB_REPOSITORY": REPO,
                    "GH_TOKEN": "test-token",
                },
                capture_output=True,
                text=True,
                timeout=5,
            )
        finally:
            server.shutdown()
            thread.join()

    if error is None:
        assert result.returncode == 0, result.stderr
    else:
        assert result.returncode != 0
        assert error in result.stderr
