"""Decide whether a PR image can publish, or clean up its versions if the PR is closed."""

import json
import os
import re
import subprocess
import sys
from urllib.error import HTTPError
from urllib.request import Request, urlopen


class GitHubHTTPError(Exception):
    def __init__(self, method: str, url: str, error: HTTPError):
        self.status = error.code
        self.body = error.read().decode(errors="replace")
        super().__init__(f"{method} {url}: HTTP {self.status}: {self.body!r}")


def request(method: str, url: str):
    try:
        return urlopen(
            Request(
                url,
                method=method,
                headers={
                    "Accept": "application/vnd.github+json",
                    "Authorization": f"Bearer {os.environ['GH_TOKEN']}",
                    "X-GitHub-Api-Version": "2022-11-28",
                },
            ),
            timeout=30,
        )
    except HTTPError as exc:
        error = GitHubHTTPError(method, url, exc)
        print(error, file=sys.stderr)
        raise error from exc


def list_versions(versions: str) -> list[dict]:
    versions_found = []
    page = versions
    while page:
        try:
            with request("GET", page) as response:
                versions_found.extend(json.load(response))
                next_page = re.search(r'<([^>]+)>; rel="next"', response.headers.get("Link", ""))
        except GitHubHTTPError as exc:
            if exc.status == 404 and page == versions:
                return []
            raise
        page = next_page[1] if next_page else None
    return versions_found


def belongs_to_pr(version: dict, image: str, source: str, tag: str) -> bool:
    tags = version["metadata"]["container"]["tags"]
    if tag in tags and tags != [tag]:
        raise SystemExit(f"Refusing to delete {tag}: it shares a package version with another tag.")
    if tags:
        return tags == [tag]

    digest = version.get("name", "")
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
        return False
    try:
        result = subprocess.run(
            ["skopeo", "inspect", "--config", f"docker://{image}@{digest}"],
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        )
        config = json.loads(result.stdout).get("config") or {}
    except (subprocess.SubprocessError, json.JSONDecodeError):
        print(f"Could not inspect untagged GHCR version {version['id']}; keeping it.", file=sys.stderr)
        return False

    labels = config.get("Labels") or {}
    return (
        labels.get("org.opencontainers.image.source") == source
        and f"TALLYBADGER_RELEASE={tag}" in (config.get("Env") or [])
    )


def delete_pr_versions(api: str, repository: str, tag: str) -> None:
    owner = repository.split("/")[0]
    package = f"{api}/users/{owner}/packages/container/tallybadger"
    versions = f"{package}/versions"
    image = f"ghcr.io/{owner.lower()}/tallybadger"
    source = f"{os.environ['GITHUB_SERVER_URL']}/{repository}"
    matching = [
        version for version in list_versions(versions)
        if belongs_to_pr(version, image, source, tag)
    ]
    matching.sort(key=lambda version: bool(version["metadata"]["container"]["tags"]))

    for version in matching:
        version_id = version["id"]
        try:
            with request("DELETE", f"{versions}/{version_id}"):
                print(f"Deleted GHCR version {version_id} for {tag}.", file=sys.stderr)
        except GitHubHTTPError as exc:
            if exc.status != 400 or "last version" not in exc.body.casefold():
                raise
            remaining = list_versions(versions)
            if (
                not any(version["id"] == version_id for version in remaining)
                or not all(belongs_to_pr(version, image, source, tag) for version in remaining)
            ):
                raise
            with request("DELETE", package):
                print(f"Deleted GHCR package: all {len(remaining)} remaining versions belonged to {tag}.", file=sys.stderr)
            return


def main(pr_number: str, built_head: str) -> None:
    if not re.fullmatch(r"[1-9][0-9]*", pr_number):
        raise SystemExit("The PR number must be a positive integer.")
    api = os.environ["GITHUB_API_URL"]
    repository = os.environ["GITHUB_REPOSITORY"]
    with request("GET", f"{api}/repos/{repository}/pulls/{pr_number}") as response:
        pr = json.load(response)

    if pr["state"] == "closed":
        delete_pr_versions(api, repository, f"pr-{pr_number}")
        print("false")
    else:
        print("true" if pr["state"] == "open" and pr["head"]["sha"] == built_head else "false")


if __name__ == "__main__":
    main(*sys.argv[1:])
