"""Pick the commit IndexNow should compare against: the last release whose IndexNow went out.

A release run keeps a small marker (artifact "indexnow-sent", holding only its commit) once its
IndexNow submission is accepted. Runs that were cancelled or failed keep none, so the next run
compares from the last marker and resends everything changed since, not only its own push.

Prints one line for the workflow:
  <sha>   compare from this commit
  all     markers exist but none is in this branch's history (rewritten history): send everything
  (empty) no marker found or the lookup failed: the caller falls back to the push's own "before"

Uses the run's own GITHUB_TOKEN (actions: read); nothing else.
"""

import json
import os
import subprocess
import sys
import urllib.request
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
MARKER_NAME = "indexnow-sent"


def _git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=False)


def commits_since(sha, cwd=ROOT_DIR):
    """Commits from sha to HEAD, or None when sha is not in HEAD's (fetched) history."""
    if _git(cwd, "merge-base", "--is-ancestor", sha, "HEAD").returncode != 0:
        return None
    count = _git(cwd, "rev-list", "--count", f"{sha}..HEAD").stdout.strip()
    return int(count) if count.isdigit() else None


def _list_markers():
    repo = os.environ.get("GITHUB_REPOSITORY")
    token = os.environ.get("GITHUB_TOKEN")
    if not repo or not token:
        return None
    api = os.environ.get("GITHUB_API_URL", "https://api.github.com")
    request = urllib.request.Request(
        f"{api}/repos/{repo}/actions/artifacts?name={MARKER_NAME}&per_page=50",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                 "User-Agent": "SoulibIndexNow/1.0"},
    )
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.load(response).get("artifacts") or []


def choose_base(artifacts, distance, branch="main"):
    """The marked commit closest to HEAD in its history; see the module doc for the results.

    Every marked commit had all changes up to it sent (its own run compared from the marker
    before it), so the closest one is enough even if an older commit was re-run later.
    """
    markers = [
        item for item in artifacts or []
        if not item.get("expired") and (item.get("workflow_run") or {}).get("head_branch") == branch
        and (item.get("workflow_run") or {}).get("head_sha")
    ]
    if not markers:
        return ""
    reachable = []
    for sha in dict.fromkeys(item["workflow_run"]["head_sha"] for item in markers):
        steps = distance(sha)
        if steps is not None:
            reachable.append((steps, sha))
    return min(reachable)[1] if reachable else "all"


def main():
    try:
        artifacts = _list_markers()
    except Exception as exc:  # the lookup must never stop the release
        print(f"marker lookup failed ({exc.__class__.__name__})", file=sys.stderr)
        artifacts = None
    print(choose_base(artifacts, commits_since) if artifacts is not None else "")


if __name__ == "__main__":
    main()
