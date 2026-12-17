#!/usr/bin/env python3
"""Make an Instagram card-news set (1080x1350 PNGs + caption) from one blog post.

    python scripts/make_card_news.py <slug> [--out DIR] [--no-live]

Card text comes from content/cards/<slug>.json, written for a phone screen
(headline, sub line, one short line per book, caption, up to 5 hashtags). When
that file is missing, a draft is built from the post's search cards and saved
next to the output as spec-draft.json so it can be rewritten and moved there.

"서울 전자도서관 N곳" is counted from a live search at run time (distinct
libraries holding the same title and author, and publisher when the spec names
one). A partial search keeps the confirmed count only; data.json records it.

Pictures follow the blog rules: book covers already used by the post, and for a
film post its one official poster from web/static/img/blog/posters/. No other
photos. Rendering uses headless Google Chrome with the site's font (Pretendard).
"""
from __future__ import annotations

import argparse
import base64
import html
import json
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
BLOG = ROOT / "content" / "blog"
CARDS = ROOT / "content" / "cards"
sys.path.insert(0, str(WEB))
sys.path.insert(0, str(ROOT / "scripts"))

CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
W, H = 1080, 1350
MAX_BOOKS = 5
MAX_TAGS = 5
SEARCH_RE = re.compile(r"\[\[soulib-search:([^\]]+)\]\]")
POSTER_RE = re.compile(r"!\[(「[^」]+」 공식 포스터 — 제공: [^\]]+)\]\((/static/img/blog/posters/[^)]+)\)")

INK, SUB, FAINT, TINT = "#191919", "#6b6b6b", "#9b9b9b", "#f6f4f1"


def load_post(slug: str) -> tuple[dict, str]:
    text = (BLOG / f"{slug}.md").read_text(encoding="utf-8")
    _, fm, body = text.split("---", 2)
    meta = {}
    for line in fm.strip().splitlines():
        key, _, value = line.partition(":")
        meta[key.strip()] = value.strip()
    return meta, body


def post_books(body: str) -> list[dict]:
    books = []
    for match in SEARCH_RE.finditer(body):
        parts = [p.strip() for p in match.group(1).split("|")]
        books.append({"title": parts[0], "author": parts[1], "note": parts[2] if len(parts) > 2 else ""})
    return books


def draft_spec(meta: dict, books: list[dict]) -> dict:
    head = re.split(r"[,，]", meta.get("title", ""), maxsplit=1)
    return {
        "draft": True,
        "headline": head[0].strip(),
        "sub": head[1].strip() if len(head) > 1 else "",
        "books": [{"title": b["title"], "line": b["note"]} for b in books[:MAX_BOOKS]],
        "caption": meta.get("description", ""),
        "hashtags": ["책추천", "전자도서관", "소울립"],
    }


def live_count(title: str, author: str, publisher: str = "") -> dict:
    from blog_live_search_audit import SearchCard, is_exact_book_match
    from live_search.service import live_search

    card = SearchCard(path=Path("-"), line_no=0, title=title, author=author, note="", label=title)
    payload = live_search(title, "title", limit=10, refine=author)
    libraries, partial, failed = set(), False, set()
    for item in payload.get("items") or []:
        if not is_exact_book_match(item, card):
            continue
        if publisher and publisher not in (item.get("publisher") or ""):
            continue
        for lib in item.get("libraries") or []:
            libraries.add(lib.get("short") or lib.get("code"))
        if item.get("counts_partial"):
            partial = True
            failed.update(item.get("failed_libraries") or [])
    return {"count": len(libraries), "libraries": sorted(libraries), "partial": partial, "failed": sorted(failed)}


def image_size(path: Path) -> tuple[int, int]:
    out = subprocess.run(["sips", "-g", "pixelWidth", "-g", "pixelHeight", str(path)], capture_output=True, text=True).stdout
    nums = [int(n) for n in re.findall(r"pixel(?:Width|Height): (\d+)", out)]
    return (nums[0], nums[1]) if len(nums) == 2 else (0, 0)


def fetch(url: str, dest: Path) -> Path | None:
    if not dest.exists():
        result = subprocess.run(["curl", "-sfL", "-m", "30", "-A", "SoulibCardNews/1.0 (https://www.soulib.kr)", "-o", str(dest), url])
        if result.returncode != 0:
            dest.unlink(missing_ok=True)
            return None
    return dest if image_size(dest)[1] else None


def cover_file(slug: str, title: str, cache: Path) -> Path | None:
    """The post's own cover for this book; a larger copy from the same recorded source when one loads."""
    local, urls = None, []
    assets = BLOG / "_assets" / f"{slug}.json"
    if assets.exists():
        for cover in json.loads(assets.read_text(encoding="utf-8")).get("covers") or []:
            if cover.get("title") == title:
                urls = cover.get("urls") or []
                if (ROOT / cover["file"]).exists():
                    local = ROOT / cover["file"]
    if local is None:
        from blog_posts import BLOG_SEARCH_CARD_COVERS

        url = BLOG_SEARCH_CARD_COVERS.get(title)
        if url and (WEB / url.lstrip("/")).exists():
            local = WEB / url.lstrip("/")
    best = local
    best_h = image_size(local)[1] if local else 0
    cache.mkdir(parents=True, exist_ok=True)
    for i, url in enumerate(urls):
        got = fetch(url, cache / f"{re.sub(r'[^0-9A-Za-z가-힣]+', '-', title)}-{i}{Path(url.split('?')[0]).suffix or '.jpg'}")
        if got and image_size(got)[1] > best_h * 1.2:
            best, best_h = got, image_size(got)[1]
    return best


def data_uri(path: Path) -> str:
    kind = "png" if path.suffix.lower() == ".png" else "jpeg"
    return f"data:image/{kind};base64," + base64.b64encode(path.read_bytes()).decode()


def esc(text: str) -> str:
    return html.escape(text).replace("\n", "<br>")


BASE_CSS = f"""
@import url('https://cdn.jsdelivr.net/gh/orioncactus/pretendard@1.3.8/dist/web/static/pretendard.css');
* {{ margin:0; padding:0; box-sizing:border-box; }}
html, body {{ width:{W}px; height:{H}px; overflow:hidden; background:#fff; }}
body {{ font-family:'Pretendard', -apple-system, 'Noto Sans KR', sans-serif; color:{INK};
       -webkit-font-smoothing:antialiased; word-break:keep-all; }}
.card {{ position:relative; width:{W}px; height:{H}px; padding:96px 88px; display:flex; flex-direction:column; }}
.brand {{ font-size:30px; font-weight:600; letter-spacing:-0.01em; color:{INK}; }}
.foot {{ position:absolute; left:88px; right:88px; bottom:72px; display:flex; justify-content:space-between;
        font-size:34px; color:{SUB}; }}
img.cover {{ display:block; border-radius:14px; box-shadow:0 2px 18px rgba(0,0,0,.10); }}
"""


def page(inner: str, extra_css: str = "") -> str:
    return f"<!doctype html><html lang=ko><head><meta charset=utf-8><style>{BASE_CSS}{extra_css}</style></head><body>{inner}</body></html>"


def cover_card(spec: dict, covers: list[Path], poster: Path | None, total: int, poster_caption: str = "") -> str:
    if poster:
        art = f'<figure><img class="cover poster" src="{data_uri(poster)}"><figcaption>{esc(poster_caption)}</figcaption></figure>'
        art_css = f".art img.poster {{ height:640px; width:auto; }} .art figcaption {{ margin-top:16px; font-size:24px; color:{FAINT}; text-align:center; }}"
    else:
        shown = covers[:5]
        art = "".join(f'<img class="cover" src="{data_uri(p)}" style="z-index:{10 - i}">' for i, p in enumerate(shown))
        art_css = ".art img { height:450px; width:auto; margin-left:-170px; } .art img:first-child { margin-left:0; }"
    css = f"""
    .head {{ margin-top:96px; font-size:84px; line-height:1.22; font-weight:700; letter-spacing:-0.035em; }}
    .sub {{ margin-top:32px; font-size:40px; line-height:1.4; color:{SUB}; font-weight:500; letter-spacing:-0.02em; }}
    .art {{ margin-top:auto; margin-bottom:auto; padding-bottom:40px; display:flex; justify-content:center; align-items:center; }}
    {art_css}
    """
    inner = f"""<div class="card"><div class="brand">soulib</div>
    <div class="head">{esc(spec['headline'])}</div>
    {f'<div class="sub">{esc(spec["sub"])}</div>' if spec.get('sub') else ''}
    <div class="art">{art}</div>
    <div class="foot"><span></span><span>1 / {total}</span></div></div>"""
    return page(inner, css)


def book_card(book: dict, author: str, cover: Path | None, count: dict, index: int, total: int, as_of: str) -> str:
    css = f"""
    .art {{ margin-top:36px; height:580px; display:flex; justify-content:center; align-items:center; }}
    .art img {{ height:560px; width:auto; max-width:500px; object-fit:contain; }}
    .title {{ margin-top:40px; font-size:58px; line-height:1.25; font-weight:700; letter-spacing:-0.03em; text-align:center; }}
    .author {{ margin-top:12px; font-size:32px; color:{SUB}; text-align:center; }}
    .line {{ margin-top:30px; font-size:42px; line-height:1.4; font-weight:500; letter-spacing:-0.02em; text-align:center; }}
    .loan {{ align-self:center; margin-top:36px; padding:22px 42px; border-radius:999px; background:#ebe6df;
             font-size:40px; font-weight:700; letter-spacing:-0.02em; color:{INK}; }}
    """
    art = f'<img class="cover" src="{data_uri(cover)}">' if cover else ""
    name = book.get("short") or book["title"]
    loan = f"서울 전자도서관 {count['count']}곳 무료 대출"
    inner = f"""<div class="card"><div class="brand">soulib</div>
    <div class="art">{art}</div>
    <div class="title">{esc(name)}</div>
    <div class="author">{esc(author)}</div>
    <div class="line">{esc(book['line'])}</div>
    <div class="loan">{loan}</div>
    <div class="foot"><span>{as_of} 소장 기준</span><span>{index} / {total}</span></div></div>"""
    return page(inner, css)


def end_card(total: int) -> str:
    css = f"""
    .head {{ margin-top:auto; font-size:92px; line-height:1.2; font-weight:700; letter-spacing:-0.035em; }}
    .sub {{ margin-top:40px; margin-bottom:auto; font-size:42px; line-height:1.45; color:{SUB}; font-weight:500; letter-spacing:-0.02em; }}
    """
    inner = f"""<div class="card"><div class="brand">soulib</div>
    <div class="head">soulib.kr에서<br>책 이름 검색</div>
    <div class="sub">서울 전자도서관 27곳에서<br>어디에 있는지 한 번에 보여 줍니다.</div>
    <div class="foot"><span></span><span>{total} / {total}</span></div></div>"""
    return page(inner, css)


def render(html_text: str, out_png: Path, workdir: Path) -> None:
    src = workdir / (out_png.stem + ".html")
    src.write_text(html_text, encoding="utf-8")
    subprocess.run(
        [CHROME, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--force-device-scale-factor=1",
         f"--window-size={W},{H}", "--virtual-time-budget=4000", f"--screenshot={out_png}", src.as_uri()],
        check=True, capture_output=True, timeout=120,
    )


def caption_text(spec: dict, books: list[dict]) -> str:
    tags = [t.lstrip("#") for t in spec.get("hashtags", [])][:MAX_TAGS]
    lines = [spec.get("caption", "").strip(), ""]
    lines += [f"· {b.get('short') or b['title']}" for b in books]
    lines += ["", "soulib.kr에서 책 이름을 검색하면 서울 전자도서관 어디에 있는지 바로 나옵니다.", "", " ".join("#" + t for t in tags)]
    return "\n".join(lines).strip() + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("slug")
    ap.add_argument("--out", type=Path, help="output folder (default: artifacts/cardnews/<slug>)")
    ap.add_argument("--no-live", action="store_true", help="skip live counts (layout check only)")
    args = ap.parse_args(argv)

    meta, body = load_post(args.slug)
    found = {b["title"]: b for b in post_books(body)}
    spec_path = CARDS / f"{args.slug}.json"
    spec = json.loads(spec_path.read_text(encoding="utf-8")) if spec_path.exists() else draft_spec(meta, list(found.values()))
    books = spec["books"][:MAX_BOOKS]
    if len(spec.get("hashtags", [])) > MAX_TAGS:
        print(f"warning: only the first {MAX_TAGS} hashtags are used", file=sys.stderr)
    missing = [b["title"] for b in books if b["title"] not in found]
    if missing:
        raise SystemExit(f"books not in the post's search cards: {missing}")

    out = args.out or (ROOT / "artifacts" / "cardnews" / args.slug)
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    as_of = f"{date.today().month}월 {date.today().day}일"
    poster_match = POSTER_RE.search(body)
    poster = WEB / poster_match.group(2).lstrip("/") if poster_match else None

    covers, counts = [], {}
    for b in books:
        covers.append(cover_file(args.slug, b["title"], out.parent / "_covers"))
        counts[b["title"]] = {"count": 0, "skipped": True} if args.no_live else live_count(b["title"], found[b["title"]]["author"], b.get("publisher", ""))
    zero = [t for t, c in counts.items() if not c.get("skipped") and c["count"] == 0]
    if zero:
        raise SystemExit(f"no Seoul e-library holds these right now, drop them from the spec: {zero}")

    total = len(books) + 2
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        render(cover_card(spec, [c for c in covers if c], poster, total, poster_match.group(1) if poster_match else ""), out / "01.png", work)
        for i, b in enumerate(books, start=2):
            render(book_card(b, found[b["title"]]["author"], covers[i - 2], counts[b["title"]], i, total, as_of), out / f"{i:02d}.png", work)
        render(end_card(total), out / f"{total:02d}.png", work)

    (out / "caption.txt").write_text(caption_text(spec, books), encoding="utf-8")
    (out / "data.json").write_text(json.dumps(
        {"slug": args.slug, "as_of": date.today().isoformat(), "spec": "draft" if spec.get("draft") else str(spec_path.relative_to(ROOT)),
         "poster": poster_match.group(1) if poster_match else None, "counts": counts}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    if spec.get("draft"):
        (out / "spec-draft.json").write_text(json.dumps(spec, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"{out}: {total} cards")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
