"""Update web/data/book_page_changes.json after a catalog refresh (see web/book_page_changes.py).

  python scripts/update_book_page_changes.py              # today's catalog: changed pages get today
  python scripts/update_book_page_changes.py --from-git   # rebuild from the catalog's git history

--from-git replays every commit of web/data/seo_books_catalog.json on the current
branch, oldest first, and dates each change by its commit day (Korea time). It needs
the full history (actions/checkout with fetch-depth: 0).
"""

import argparse
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT_DIR / "web"))

import book_page_changes  # noqa: E402
import seo_books  # noqa: E402

CATALOG_REL = "web/data/seo_books_catalog.json"
KST = timezone(timedelta(hours=9))


def _git(*args):
    return subprocess.run(["git", *args], cwd=ROOT_DIR, capture_output=True, check=True).stdout


def _books(catalog_path):
    previous = os.environ.get("SEO_BOOKS_CATALOG_PATH")
    os.environ["SEO_BOOKS_CATALOG_PATH"] = str(catalog_path)
    seo_books._BOOKS_CACHE["signature"] = None
    try:
        return seo_books.get_seo_books()
    finally:
        if previous is None:
            os.environ.pop("SEO_BOOKS_CATALOG_PATH", None)
        else:
            os.environ["SEO_BOOKS_CATALOG_PATH"] = previous
        seo_books._BOOKS_CACHE["signature"] = None


def from_git():
    commits = _git("log", "--reverse", "--format=%H %ct", "--", CATALOG_REL).decode().split("\n")
    records = {}
    with tempfile.TemporaryDirectory() as folder:
        for number, line in enumerate(row for row in commits if row.strip()):
            sha, stamp = line.split()
            day = datetime.fromtimestamp(int(stamp), KST).strftime("%Y-%m-%d")
            path = Path(folder) / f"catalog-{number}.json"
            try:
                path.write_bytes(_git("show", f"{sha}:{CATALOG_REL}"))
            except subprocess.CalledProcessError:
                continue  # the file was removed in this commit
            records = book_page_changes.updated(records, _books(path), day)
    return records


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--from-git", action="store_true")
    parser.add_argument("--today", default="", help="YYYY-MM-DD (default: today in Korea)")
    args = parser.parse_args()
    if args.from_git:
        records = from_git()
    else:
        today = args.today or datetime.now(KST).strftime("%Y-%m-%d")
        records = book_page_changes.updated(book_page_changes.load(), seo_books.get_seo_books(), today)
    path = Path(book_page_changes.DATA_PATH)
    text = book_page_changes.dump(records)
    if path.exists() and path.read_text(encoding="utf-8") == text:
        print("Book page change days unchanged.")
        return 0
    path.write_text(text, encoding="utf-8")
    days = sorted({row["day"] for row in records.values()})
    print(f"{len(records)} book pages; change days {days[0] if days else '-'}..{days[-1] if days else '-'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
