"""Require the latest push CI run for the selected main commit to be green."""

import json
import os
import sys
from urllib.request import Request, urlopen


def github_json(path: str):
    api = os.environ["GITHUB_API_URL"]
    repository = os.environ["GITHUB_REPOSITORY"]
    request = Request(
        f"{api}/repos/{repository}/{path}",
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {os.environ['GH_TOKEN']}",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    with urlopen(request, timeout=30) as response:
        return json.load(response)


def check_release_ci(selected_sha: str) -> None:
    runs = github_json("actions/workflows/ci.yml/runs?branch=main&event=push&per_page=1")["workflow_runs"]
    main_sha = github_json("branches/main")["commit"]["sha"]
    if main_sha != selected_sha:
        raise SystemExit(f"main is now at {main_sha}, not the selected commit {selected_sha}.")
    if not runs:
        raise SystemExit(f"No push CI run found for main at {main_sha}.")

    latest = runs[0]
    if latest["head_sha"] != main_sha:
        raise SystemExit(f"Latest main push CI is for {latest['head_sha']}, not {main_sha}.")
    if latest["status"] != "completed" or latest["conclusion"] != "success":
        raise SystemExit(
            f"Latest main push CI for {main_sha} is not green: "
            f"status={latest['status']}, conclusion={latest['conclusion']}."
        )


if __name__ == "__main__":
    check_release_ci(sys.argv[1])
