"""Notify Naver and Bing (IndexNow) about new or changed public pages.

Runs after a production deploy in GitHub Actions. Exits non-zero unless every batch was
accepted by at least one endpoint; only then does the release keep its "sent" marker
(see scripts/indexnow_base.py).

  python scripts/indexnow_submit.py --before <sha>   # pages changed since <sha>
  python scripts/indexnow_submit.py --all            # every page in the live sitemaps

Changed pages are worked out from the git diff:
  content/blog/<slug>.md          -> /blog/<slug> (+ /blog)
  content/books/<slug>.md         -> /books/<slug> (book write-up added or edited)
  web/data/seo_books_catalog.json -> /books/<slug> for new books or changed holdings (+ /books)
  web/data/library_guides_{research,screen}.json, web/library_guides.py -> /libraries/*
  web/data/indexnow_full_resubmit.txt changed -> every URL in the live sitemaps

The key file is served by the app at /<key>.txt (see INDEXNOW_KEY in web/app_search.py).
"""

import argparse
import ast
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import quote
from xml.etree import ElementTree

ROOT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT_DIR / "web"))

BASE = "https://www.soulib.kr"
HOST = "www.soulib.kr"
ENDPOINTS = (
    "https://searchadvisor.naver.com/indexnow",
    "https://api.indexnow.org/indexnow",
)
CATALOG_REL = "web/data/seo_books_catalog.json"
GUIDE_RELS = {
    "web/data/library_guides_research.json",
    "web/data/library_guides_screen.json",
    "web/library_guides.py",
}
# Editing this file (e.g. bumping the date inside) makes the next deploy resubmit every sitemap URL.
FULL_RESUBMIT_REL = "web/data/indexnow_full_resubmit.txt"


def _key():
    source = (ROOT_DIR / "web" / "app_search.py").read_text(encoding="utf-8")
    match = re.search(r'INDEXNOW_KEY\s*=\s*"([0-9a-f]{32})"', source)
    if not match:
        raise SystemExit("INDEXNOW_KEY not found in web/app_search.py")
    return match.group(1)


def _guide_keys():
    """Guide page keys read from the source: the deploy job has no app packages (requests) to import it."""
    tree = ast.parse((ROOT_DIR / "web" / "library_guides.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "GUIDE_ORDER":
            return [key for key, _area in ast.literal_eval(node.value)]
    raise SystemExit("GUIDE_ORDER not found in web/library_guides.py")


def _git(*args):
    return subprocess.run(["git", "-c", "core.quotepath=false", *args], cwd=ROOT_DIR, capture_output=True, text=True, check=False).stdout


def _fetch(url):
    request = urllib.request.Request(url, headers={"User-Agent": "SoulibIndexNow/1.0"})
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.read().decode("utf-8", "replace")


def _sitemap_urls():
    urls = []
    for path in ("/sitemap-static.xml", "/sitemap-ebooks.xml"):
        root = ElementTree.fromstring(_fetch(BASE + path))
        for loc in root.iter():
            if loc.tag.endswith("loc") and loc.text:
                urls.append(loc.text.strip())
    return urls


def _changed_urls(before):
    changed = [line.strip() for line in _git("diff", "--name-only", f"{before}..HEAD").splitlines() if line.strip()]
    if FULL_RESUBMIT_REL in changed:
        return _sitemap_urls()
    urls = []
    for path in changed:
        match = re.fullmatch(r"content/blog/([^/_][^/]*)\.md", path)
        if match and (ROOT_DIR / path).exists():
            urls.extend([f"{BASE}/blog/{quote(match.group(1))}", f"{BASE}/blog"])
        match = re.fullmatch(r"content/books/([^/_][^/]*)\.md", path)
        if match and (ROOT_DIR / path).exists():
            urls.append(f"{BASE}/books/{quote(match.group(1))}")
    if GUIDE_RELS.intersection(changed):
        urls.append(f"{BASE}/libraries")
        urls.extend(f"{BASE}/libraries/{key}" for key in _guide_keys())
    if CATALOG_REL in changed:
        import seo_books

        try:
            old = json.loads(_git("show", f"{before}:{CATALOG_REL}") or "{}")
        except json.JSONDecodeError:
            old = {}
        old_counts = {
            seo_books._book_key(book): int(book.get("library_count") or 0)
            for book in old.get("books") or []
        }
        for book in seo_books.get_seo_books():
            snapshot = book.get("snapshot")
            if not snapshot:
                continue
            key = seo_books._book_key(book)
            if old_counts.get(key) != int(snapshot.get("library_count") or 0):
                urls.append(f"{BASE}/books/{quote(book['slug'])}")
        urls.append(f"{BASE}/books")
    return urls


def _submit(urls, key, dry_run=False):
    """True when every chunk was accepted (HTTP 200/202) by at least one endpoint."""
    all_accepted = True
    for start in range(0, len(urls), 10000):
        chunk = urls[start:start + 10000]
        body = json.dumps(
            {"host": HOST, "key": key, "keyLocation": f"{BASE}/{key}.txt", "urlList": chunk}
        ).encode("utf-8")
        accepted = dry_run
        for endpoint in ENDPOINTS:
            if dry_run:
                print(f"dry-run {endpoint}: {len(chunk)} urls")
                continue
            request = urllib.request.Request(
                endpoint, data=body, method="POST",
                headers={"Content-Type": "application/json; charset=utf-8", "User-Agent": "SoulibIndexNow/1.0"},
            )
            try:
                with urllib.request.urlopen(request, timeout=30) as response:
                    print(f"{endpoint}: HTTP {response.status} ({len(chunk)} urls)")
                    accepted = accepted or response.status in (200, 202)
            except urllib.error.HTTPError as exc:
                # 202 = accepted, 422/400 = bad urls, 403 = key not verified yet, 429 = too many
                print(f"{endpoint}: HTTP {exc.code} ({len(chunk)} urls)")
            except Exception as exc:
                print(f"{endpoint}: failed ({exc.__class__.__name__})")
        all_accepted = all_accepted and accepted
    return all_accepted


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--before", help="git sha of the previous deploy")
    parser.add_argument("--all", action="store_true", help="submit every URL in the live sitemaps")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    key = _key()
    if args.all or not args.before or set(args.before) == {"0"}:
        urls = _sitemap_urls()
    else:
        urls = _changed_urls(args.before)
    urls = list(dict.fromkeys(urls))
    if not urls:
        print("No public page changes to submit.")
        return
    if not args.dry_run:
        served = _fetch(f"{BASE}/{key}.txt").strip()
        if served != key:
            raise SystemExit("IndexNow key file is not served correctly; skipping submission.")
    print(f"Submitting {len(urls)} urls")
    for url in urls[:10]:
        print(f"  {url}")
    if not _submit(urls, key, dry_run=args.dry_run):
        # The release keeps no "sent" marker, so the next release resends these pages.
        raise SystemExit("IndexNow did not accept the submission.")


if __name__ == "__main__":
    main()
