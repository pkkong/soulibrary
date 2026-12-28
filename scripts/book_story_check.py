"""Check book write-ups in content/books/*.md (rules: content/books/_README.md)."""

import re
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT_DIR / "web"))

from blog_posts import _parse_frontmatter  # noqa: E402
import seo_books  # noqa: E402

STORY_DIR = ROOT_DIR / "content" / "books"
MIN_CHARS, MAX_CHARS = 650, 1500
BANNED = [
    "셈이다",
    "에 따르면", "에 의하면", "라고 전했", "고 전했다", "라고 밝혔", "보도했",
    "Soulib", "소울립", "전자도서관", "빌려 보", "빌려 읽",
    "깊은 울림", "선사한다", "선사하는", "라고 할 수 있다", "다양한",
    "꼭 읽어야", "필독서",
    "의 여정", "을 일깨운다", "를 일깨운다", "의미가 있다", "많은 독자의 사랑", "에 다름 아니다",
]
LINK_RE = re.compile(r"\[([^\]]+)\]\((https://[^)\s]+)\)")


def _plain(body):
    text = LINK_RE.sub(r"\1", body)
    return re.sub(r"\*\*|__", "", text)


def _sentences(text):
    return [s.strip() for s in re.split(r"(?<=[.!?다요])\s+", text) if len(s.strip()) >= 25]


def check(paths):
    pages = {book["slug"]: book for book in seo_books.get_seo_books()}
    slugs = set(pages)
    errors = []
    seen = {}
    for path in paths:
        name = path.name
        meta, body = _parse_frontmatter(path.read_text(encoding="utf-8"))
        slug = path.stem
        problems = []
        if slug not in slugs:
            problems.append("slug가 책 페이지에 없음")
        else:
            # The page must show the book the write-up is about: '시크릿' was '위대한 시크릿' (12-29).
            page = pages[slug]
            matched = (page.get("snapshot") or {}).get("matched_title") or ""
            if matched and seo_books.other_book(page["title"], page.get("author"), matched):
                problems.append(f"책 페이지가 다른 책에 연결됨: 도서관의 책은 『{matched}』")
        if not meta.get("title") or not meta.get("updated"):
            problems.append("frontmatter title/updated 없음")
        plain = _plain(body).strip()
        length = len(plain)
        if not MIN_CHARS <= length <= MAX_CHARS:
            problems.append(f"길이 {length}자 (기준 {MIN_CHARS}~{MAX_CHARS})")
        links = LINK_RE.findall(body)
        hosts = {re.sub(r"^https://(www\.)?", "", url).split("/")[0] for _, url in links}
        if len(links) < 2 or len(hosts) < 2:
            problems.append(f"출처 링크 부족 (링크 {len(links)}개, 도메인 {len(hosts)}곳)")
        for word in BANNED:
            if word in plain:
                problems.append(f"금지 표현: {word}")
        if re.match(r"\s*이 책은", plain):
            problems.append("'이 책은'으로 시작")
        if re.search(r"^\s*([-*]|\d+\.)\s", body, re.M):
            problems.append("목록 형식 사용")
        for sentence in _sentences(plain):
            key = re.sub(r"\s+", "", sentence)
            if key in seen and seen[key] != name:
                problems.append(f"다른 파일({seen[key]})과 같은 문장: {sentence[:30]}…")
            seen.setdefault(key, name)
        if problems:
            errors.append((name, problems))
    return errors


def main():
    all_paths = sorted(p for p in STORY_DIR.glob("*.md") if not p.name.startswith("_"))
    wanted = {Path(arg).name for arg in sys.argv[1:]}
    errors = [e for e in check(all_paths) if not wanted or e[0] in wanted]
    if errors:
        for name, problems in errors:
            print(f"FAIL {name}")
            for problem in problems:
                print(f"  - {problem}")
        sys.exit(1)
    print(f"book_story_check: ok ({len(wanted) or len(all_paths)} file(s))")


if __name__ == "__main__":
    main()
