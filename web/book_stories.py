"""Short editorial write-ups shown under the holding libraries on /books/<slug>.

One markdown file per book: content/books/<slug>.md
  ---
  title: 책 제목
  author: 저자
  updated: 2026-12-03
  ---
  paragraphs with [linked phrases](https://source) and **bold** ...

Books without a file simply show no write-up (no boilerplate filler).
"""

import html as html_lib
import os
import re
from functools import lru_cache

from blog_posts import _inline, _parse_frontmatter, keep_particles

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STORY_DIR = os.path.join(ROOT_DIR, "content", "books")


def _render(body):
    blocks = [block.strip() for block in re.split(r"\n\s*\n", body or "") if block.strip()]
    html_blocks = []
    for block in blocks:
        text = " ".join(line.strip() for line in block.splitlines())
        if text.startswith("## "):
            html_blocks.append(f"<h3>{_inline(text[3:].strip())}</h3>")
        else:
            html_blocks.append(f"<p>{_inline(text)}</p>")
    return "\n".join(html_blocks)


@lru_cache(maxsize=4096)
def _load(path, mtime):
    with open(path, "r", encoding="utf-8") as f:
        meta, body = _parse_frontmatter(f.read())
    html = _render(body)
    if not html:
        return None
    return {
        "heading": meta.get("heading") or "",
        "updated": meta.get("updated") or "",
        "html": keep_particles(html),
        # Plain text: Jinja escapes it again on output, so decode entities here.
        "text": html_lib.unescape(re.sub(r"<[^>]+>", "", html)),
    }


def get_book_story(slug):
    slug = (slug or "").strip()
    if not slug or "/" in slug or slug.startswith("."):
        return None
    path = os.path.join(STORY_DIR, f"{slug}.md")
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return None
    return _load(path, mtime)


def story_slugs():
    try:
        return {name[:-3] for name in os.listdir(STORY_DIR) if name.endswith(".md") and not name.startswith("_")}
    except OSError:
        return set()
