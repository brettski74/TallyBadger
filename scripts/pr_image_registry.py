"""Decide whether a PR image can publish, or remove its tag if the PR is closed."""

import json
import os
import re
import sys
from urllib.error import HTTPError
from urllib.request import Request, urlopen


def request(method: str, url: str):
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


def delete_pr_tag(api: str, owner: str, tag: str) -> None:
    versions = f"{api}/users/{owner}/packages/container/tallybadger/versions"
    page = versions
    while page:
        try:
            with request("GET", page) as response:
                candidates = json.load(response)
                next_page = re.search(r'<([^>]+)>; rel="next"', response.headers.get("Link", ""))
        except HTTPError as exc:
            if exc.code == 404 and page == versions:
                return
            raise

        for version in candidates:
            tags = version["metadata"]["container"]["tags"]
            if tag in tags:
                if tags != [tag]:
                    raise SystemExit(f"Refusing to delete {tag}: it shares a package version with another tag.")
                with request("DELETE", f"{versions}/{version['id']}"):
                    return
        page = next_page[1] if next_page else None


def main(pr_number: str, built_head: str) -> None:
    api = os.environ["GITHUB_API_URL"]
    repository = os.environ["GITHUB_REPOSITORY"]
    with request("GET", f"{api}/repos/{repository}/pulls/{pr_number}") as response:
        pr = json.load(response)

    if pr["state"] == "closed":
        delete_pr_tag(api, repository.split("/")[0], f"pr-{pr_number}")
        print("false")
    else:
        print("true" if pr["state"] == "open" and pr["head"]["sha"] == built_head else "false")


if __name__ == "__main__":
    main(*sys.argv[1:])
