#!/usr/bin/env python3
"""Run the vendored humanize-korean (im-not-ai) pre-score on blog posts.

Strips frontmatter and Soulib search-card lines, runs the upstream shim
(.claude/skills/humanize-korean/scripts/prepare_monolith_input.py) and prints
risk band, route hint and the lexical findings the style pass should address.

Exit code is 1 when any post scores risk_band "high" (or "mid" with --strict),
so drafts with heavy AI tells are sent back for a humanize pass before publishing.
The actual rewrite is done by the humanize-korean skill, not by this script.
"""

from __future__ import annotations

import argparse
import json
import re
import secrets
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SHIM = ROOT / ".claude/skills/humanize-korean/scripts/prepare_monolith_input.py"
CARD_RE = re.compile(r"^\s*\[\[soulib-search:[^\]]+\]\]\s*$", re.MULTILINE)
IMAGE_RE = re.compile(r"^\s*!\[[^\]]*\]\([^)]*\)\s*$", re.MULTILINE)


def post_body(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    if text.startswith("---\n"):
        end = text.find("\n---\n", 4)
        if end >= 0:
            text = text[end + 5 :]
    text = CARD_RE.sub("", text)
    text = IMAGE_RE.sub("", text)
    return text.strip()


def scan(path: Path, genre: str) -> dict:
    tag = secrets.token_hex(2)
    proc = subprocess.run(
        [sys.executable, str(SHIM), "--text", post_body(path), "--session-tag", tag, "--genre", genre],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    run_dir = None
    for line in proc.stdout.splitlines():
        if line.startswith("run_dir="):
            run_dir = Path(line.split("=", 1)[1])
    if proc.returncode != 0 or run_dir is None:
        raise RuntimeError(proc.stderr.strip() or proc.stdout.strip() or "shim failed")
    metrics = json.loads((run_dir / "00_metrics.json").read_text(encoding="utf-8"))
    combined = (run_dir / "01_input_with_metrics.txt").read_text(encoding="utf-8")
    lexical = re.search(r"\[어휘 점검\](.*?)\[어휘 점검 끝\]", combined, re.S)
    return {
        "risk_band": metrics.get("risk_band"),
        "risk_score": metrics.get("risk_score"),
        "route_hint": metrics.get("route_hint"),
        "route_reason": metrics.get("route_reason"),
        "signals": metrics.get("route_signals"),
        "lexical": lexical.group(1).strip() if lexical else "",
        "run_dir": str(run_dir.relative_to(ROOT)),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("posts", nargs="+", type=Path)
    parser.add_argument("--genre", default="column")
    parser.add_argument("--strict", action="store_true", help="fail on mid risk too")
    parser.add_argument("--quiet", action="store_true", help="omit lexical findings")
    args = parser.parse_args(argv)

    if not SHIM.exists():
        print(f"humanize shim missing: {SHIM}", file=sys.stderr)
        return 2

    failing = {"high", "mid"} if args.strict else {"high"}
    failed = False
    for post in args.posts:
        result = scan(post, args.genre)
        status = "FAIL" if result["risk_band"] in failing else "ok"
        failed = failed or status == "FAIL"
        print(
            f"[{status}] {post}: risk={result['risk_band']}({result['risk_score']}) "
            f"route={result['route_hint']} — {result['route_reason']}"
        )
        if not args.quiet and result["lexical"]:
            for line in result["lexical"].splitlines():
                if line.startswith("- ["):
                    print(f"    {line}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
