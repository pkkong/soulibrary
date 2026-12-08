#!/usr/bin/env python3
"""Record that a blog post went through the humanize-korean skill.

Usage (after the skill's verify_gates.py step):

    python3 scripts/record_humanize_run.py --slug <slug> --run-dir _workspace/<run_id> \
        --change-rate 23.4 --verdict 0

The run directory must hold the skill's 01_input.txt and final.md (proof that the
pipeline actually ran). One row per slug is kept in content/blog/_humanized.tsv;
`blog_quality_check.py --strict` refuses book and guide posts dated on or after
HUMANIZE_REQUIRED_FROM that have no row there.
"""

from __future__ import annotations

import argparse
import datetime as dt
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOG = ROOT / "content" / "blog" / "_humanized.tsv"
HEADER = "slug\trecorded\trun_id\tchange_rate\tverify_exit\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--slug", required=True)
    parser.add_argument("--run-dir", required=True, type=Path)
    parser.add_argument("--change-rate", required=True, type=float, help="verify_gates.py change rate (%%)")
    parser.add_argument("--verdict", required=True, type=int, choices=[0, 1], help="verify_gates.py exit code (0 or 1)")
    args = parser.parse_args(argv)

    run_dir = args.run_dir if args.run_dir.is_absolute() else Path.cwd() / args.run_dir
    missing = [name for name in ("01_input.txt", "final.md") if not (run_dir / name).is_file()]
    if missing:
        print(f"run dir {run_dir} is missing {', '.join(missing)} — run the humanize-korean skill first", file=sys.stderr)
        return 2
    if not (ROOT / "content" / "blog" / f"{args.slug}.md").is_file():
        print(f"no post content/blog/{args.slug}.md", file=sys.stderr)
        return 2
    if args.change_rate >= 50:
        print("change rate >= 50% means the rewrite was rejected; do not record it", file=sys.stderr)
        return 2

    rows = LOG.read_text(encoding="utf-8").splitlines(keepends=True)[1:] if LOG.exists() else []
    rows = [row for row in rows if row.split("\t", 1)[0] != args.slug]
    rows.append(f"{args.slug}\t{dt.date.today().isoformat()}\t{run_dir.name}\t{args.change_rate:.1f}\t{args.verdict}\n")
    LOG.write_text(HEADER + "".join(sorted(rows)), encoding="utf-8")
    print(f"recorded {args.slug} ({run_dir.name}, {args.change_rate:.1f}%)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
