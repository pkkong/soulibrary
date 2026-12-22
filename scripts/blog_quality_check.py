#!/usr/bin/env python3
"""Validate Soulib blog posts before automated publishing."""

from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
from datetime import datetime
from pathlib import Path


ROOT_DIR = Path(__file__).resolve().parents[1]
BLOG_DIR = ROOT_DIR / "content" / "blog"
WEB_DIR = ROOT_DIR / "web"
ALLOWED_CATEGORY_SLUGS = {"guide", "recommendations"}
ALLOWED_BOOK_TOPICS = {"trending", "awards", "celebrity", "themes"}
# Operator rule (2026-12-08): every post must go through the humanize-korean skill.
# scripts/record_humanize_run.py writes the proof row; strict mode requires it.
HUMANIZE_LOG = BLOG_DIR / "_humanized.tsv"
HUMANIZE_REQUIRED_FROM = "2026-12-09"  # posts before this were published before the gate existed


def humanized_slugs() -> set[str]:
    if not HUMANIZE_LOG.exists():
        return set()
    return {line.split("\t", 1)[0] for line in HUMANIZE_LOG.read_text(encoding="utf-8").splitlines()[1:] if line.strip()}
REQUIRED_FRONTMATTER = ("title", "description", "category", "category_slug", "date")
SUPPORTED_BODY_LINK_SCHEMES = ("http://", "https://")
SITE_PATH_RE = re.compile(r"^/(?!/)[^\s]*$")  # same-site page links open in the same tab
STRICT_MIN_BODY_CHARS = 1800  # thinness guard, not a target to pad to (see content/blog/_README.md)
BASELINE_MIN_BODY_CHARS = 800
SOULIB_SEARCH_BLOCK_RE = re.compile(r"^\[\[soulib-search:([^\]]+)\]\]$", flags=re.MULTILINE)
try:
    sys.path.insert(0, str(WEB_DIR))
    from blog_posts import BLOG_SEARCH_CARD_COVERS
except Exception:
    BLOG_SEARCH_CARD_COVERS = {}
# Opt-in featured photo (`photo:` frontmatter). Rules: content/blog/_README.md.
FEATURED_PHOTO_DIR = ROOT_DIR / "public" / "static" / "img" / "blog" / "photos" / "featured"
FEATURED_PHOTO_PREFIX = "/static/img/blog/photos/featured/"
FEATURED_PHOTO_REQUIRED_FIELDS = (
    "file", "file_small", "alt", "credit", "source_name", "source_url", "license", "license_url", "changes", "focus",
)
# CC BY 3.0 and CC BY-SA 2.0 were added on 2026-12-12 for licence chains verified and cross-reviewed
# file by file: obama-official-portrait-2009 and rm-w-korea-love-your-w-2023 (CC BY 3.0),
# bill-gates-goalkeepers-2024 (CC BY-SA 2.0). See featured/SOURCES.md.
# CC BY 2.0 and CC BY-SA 3.0 were added on 2026-12-13 for place/object photos on issue posts. Every
# allowed licence is tied to its one canonical deed URL (optionally `deed.xx` or `legalcode`), so a
# licence name can no longer sit next to another licence's link. `people` stays optional: an issue
# photo may show a place or an object with nobody in it.
FEATURED_PHOTO_LICENSE_URLS = {
    "CC BY 2.0": "https://creativecommons.org/licenses/by/2.0/",
    "CC BY 3.0": "https://creativecommons.org/licenses/by/3.0/",
    "CC BY 4.0": "https://creativecommons.org/licenses/by/4.0/",
    "CC BY-SA 2.0": "https://creativecommons.org/licenses/by-sa/2.0/",
    "CC BY-SA 3.0": "https://creativecommons.org/licenses/by-sa/3.0/",
    "CC BY-SA 4.0": "https://creativecommons.org/licenses/by-sa/4.0/",
    "CC0 1.0": "https://creativecommons.org/publicdomain/zero/1.0/",
    "Public domain": "https://creativecommons.org/publicdomain/mark/1.0/",
}
FEATURED_PHOTO_LICENSES = set(FEATURED_PHOTO_LICENSE_URLS)
FEATURED_PHOTO_SOURCE_PREFIX = "https://commons.wikimedia.org/wiki/File:"
FEATURED_PHOTO_LICENSE_URL_PREFIX = "https://creativecommons.org/"
FEATURED_PHOTO_LICENSE_URL_SUFFIX = re.compile(r"(?:deed\.[A-Za-z-]+|legalcode(?:\.[A-Za-z-]+)?)?")
# Topic format fields (2026-12-12~). Rules: content/blog/_README.md "주제별 글 형식".
BLOG_RANKINGS_JSON = BLOG_DIR / "_rankings.json"
RANKING_REQUIRED_FIELDS = ("name", "source_name", "basis", "announced", "source_url", "source_label", "checked")
FORMAT_FIELD_MAX_CHARS = 40
FORMAT_FIELD_TOPICS = {"person": "celebrity", "person_role": "celebrity", "pick_source": "celebrity", "context": "trending"}

GLOBAL_BANNED_PHRASES = (
    "Soulib에서는 제목 전체와 저자명",
    "제목 전체와 저자명",
    "결과가 여러 개라면 출판사와 표지를 대조",
    "보유 도서관 수가 많은 항목부터 확인",
    "최근 공공도서관 대출 흐름",
    "계절 리듬",
    "좋은 신호입니다",
    "관련 흐름은",
    "배경 맥락은",
    "하절기 독서문화 캠페인",
    "Soulib은 책을 찾고 비교하는 도구",
    "Soulib은 책을 찾고 보유 경로를 비교하는 도구",
    "Soulib은 책을 비교하고 찾는",
    "Soulib은 검색과 보유 비교를 돕는",
    "대출·예약·열람",
    "대출·예약·로그인·열람",
    "이 경계를 분리",
    "서비스 역할을 섞어",
    "역할을 분리",
    "검색은 됐는데",
    "왜 바로 안 읽히지",
    "왜 안 열리지",
    "혼란을 크게 줄",
    "시행착오를 크게 줄",
)
RECOMMENDATION_HERO_RE = re.compile(
    r"^/static/img/blog/recommendations/[0-9a-z-]+/hero-cover-set\.png$"
)
RECOMMENDATION_BANNED_PHRASES = (
    "전자책 추천",
    "정확한 Soulib 검색어",
    "Soulib 검색어",
    "결과에서 확인할 것",
    "결과에서 볼 포인트",
    "제목+저자",
    "제목 전체와 저자명",
    "검색 카드",
    "오늘 바로 실행",
    "행동으로 바꾸는",
    "왜 이 책이 맞는지",
    "이런 독자는 건너뛰세요",
    "먼저 답부터",
    "실행 순서",
    "입력 예시",
    "지금 사람들이 실제로 읽는",
    "입문자가 한 권을 끝내는 경험",
)
RECOMMENDATION_BANNED_SEARCH_CARD_TITLES = {
    "원더": "Soulib에서는 영화명/별칭보다 국내 검색 가능 제목 `아름다운 아이`를 사용해야 합니다.",
    "클라라와 태양": "현재 도서관 실검색에서 실제 작품 대신 해설서가 잡히므로 추천 카드 대상으로 쓰지 않습니다.",
}
RECOMMENDATION_BANNED_PATTERNS = (
    (
        re.compile(r"Soulib은.{0,50}(?:도구|서비스|통합검색).{0,90}(?:실제|대출·예약|각\s*도서관|공급사)"),
        "do not write formulaic Soulib-vs-library role disclaimers in blog copy",
    ),
    (
        re.compile(r"(?:이|그|서비스)\s*경계.{0,24}(?:분리|구분)"),
        "do not use boundary-separation meta copy",
    ),
    (
        re.compile(r"검색은.{0,24}왜.{0,24}(?:읽히지|열리지)"),
        "do not stage fake reader confusion quotes",
    ),
    (
        re.compile(r"제목\s*전체.{0,12}저자명"),
        "title-and-author prompt should not be written as a user instruction",
    ),
    (
        re.compile(r"표지.{0,24}출판사.{0,24}(?:대조|확인)"),
        "do not repeat cover/publisher comparison instructions in recommendation copy",
    ),
    (
        re.compile(r"출판사.{0,24}표지.{0,24}(?:대조|확인)"),
        "do not repeat publisher/cover comparison instructions in recommendation copy",
    ),
)
RECOMMENDATION_BANNED_HEADING_RE = re.compile(
    r"^##\s*(?:후보|추천|첫\s*번째\s*후보|두\s*번째\s*후보)\s*\d*[\.\)]?\s+",
    flags=re.MULTILINE,
)
REFERENCE_SECTION_HEADING_RE = re.compile(
    r"^##\s+(?:참고한 자료|참고 자료|출처|공식 안내와 설치 링크|References?|Sources?)\s*$",
    flags=re.MULTILINE | re.IGNORECASE,
)


def parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    if not text.startswith("---\n"):
        return {}, text
    end = text.find("\n---\n", 4)
    if end < 0:
        return {}, text
    raw_meta = text[4:end]
    body = text[end + 5 :]
    meta: dict[str, str] = {}
    for line in raw_meta.splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        meta[key.strip()] = value.strip().strip('"')
    return meta, body


def body_char_count(body: str) -> int:
    stripped = re.sub(r"!\[[^\]]*\]\([^)]+\)", "", body)
    stripped = re.sub(r"\[[^\]]+\]\([^)]+\)", "", stripped)
    stripped = re.sub(r"[#*_=`>\-\s|]", "", stripped)
    return len(stripped)


def markdown_links(body: str) -> list[tuple[str, str]]:
    return re.findall(r"(?<!!)\[([^\]]+)\]\(([^)]+)\)", body)


def markdown_images(body: str) -> list[tuple[str, str]]:
    return re.findall(r"!\[([^\]]*)\]\(([^)]+)\)", body)


def soulib_search_blocks(body: str) -> list[list[str]]:
    return [[part.strip() for part in match.split("|")] for match in SOULIB_SEARCH_BLOCK_RE.findall(body)]


def soulib_search_entries(body: str) -> list[dict]:
    entries = []
    offset = 0
    for index, line in enumerate(body.splitlines()):
        match = SOULIB_SEARCH_BLOCK_RE.fullmatch(line.strip())
        if match:
            entries.append(
                {
                    "line": index,
                    "offset": offset,
                    "parts": [part.strip() for part in match.group(1).split("|")],
                    "raw": line.strip(),
                }
            )
        offset += len(line) + 1
    return entries


def max_consecutive_search_cards(body: str) -> int:
    longest = 0
    current = 0
    for line in body.splitlines():
        stripped = line.strip()
        if SOULIB_SEARCH_BLOCK_RE.fullmatch(stripped):
            current += 1
            longest = max(longest, current)
        elif stripped:
            current = 0
    return longest


def static_path_exists(url: str) -> bool:
    if not url.startswith("/static/"):
        return False
    path = ROOT_DIR / "public" / url.lstrip("/")
    return path.is_file()


def frontmatter_image_allowed(url: str) -> bool:
    return static_path_exists(url)


# Body photos in recommendation posts (CEO decision 2026-12-17; rules: content/blog/_README.md).
# Allowed only when the picture is a free-licence photo fetched by scripts/fetch_blog_assets.py
# (row in photos/SOURCES.md from an allowed source, with a free licence) and the caption names
# the source as "사진: …". Everything else (posters, stills, book covers, screenshots) stays blocked.
BODY_PHOTO_PREFIX = "/static/img/blog/photos/"
BODY_PHOTO_SOURCES_MD = ROOT_DIR / "public" / "static" / "img" / "blog" / "photos" / "SOURCES.md"
BODY_PHOTO_MAX_PER_POST = 2
BODY_PHOTO_SOURCE_HOSTS = (
    "commons.wikimedia.org", "upload.wikimedia.org",
    "images-assets.nasa.gov", "images.nasa.gov", "www.nasa.gov", "nasa.gov",
    "www.korea.kr", "korea.kr",
    "unsplash.com", "images.unsplash.com", "www.pexels.com", "pexels.com", "images.pexels.com",
)
BODY_PHOTO_LICENSE_RE = re.compile(
    r"(public\s*domain|퍼블릭\s*도메인|cc0|cc\s*by(?:-sa)?\s*[0-9.]+|"
    r"공공누리\s*(?:제\s*)?1\s*유형|kogl\s*type\s*1|unsplash\s*license|pexels\s*license)",
    re.I,
)
BODY_PHOTO_CREDIT_RE = re.compile(r"사진\s*[:：]\s*\S")


# Official posters (owner decision 2026-12-17; rules: content/blog/_README.md).
# Only on posts about a film or drama release/original (`topic: trending`), one per post, in the
# body where the work is introduced. The file must have a row in posters/SOURCES.md taken from an
# official route (KOBIS or the distributor/producer's own site or press release), and the caption
# must read `「작품명」 공식 포스터 — 제공: 배급사명`. Stills, actor photos and pictorials stay banned.
POSTER_PREFIX = "/static/img/blog/posters/"
POSTER_SOURCES_MD = ROOT_DIR / "public" / "static" / "img" / "blog" / "posters" / "SOURCES.md"
POSTER_KIND = "공식 포스터"
POSTER_CAPTION_RE = re.compile(r"「(?P<work>[^」]+)」 공식 포스터 — 제공: (?P<by>\S.*)")
# Official routes. Add a distributor's own domain here when a poster comes from its site.
POSTER_OFFICIAL_HOSTS = (
    "www.kobis.or.kr", "kobis.or.kr",
    "www.warnerbros.co.kr", "warnerbros.co.kr",
    "www.cjenm.com", "www.lotteent.com", "www.showbox.co.kr", "www.its-new.co.kr",
    "www.disney.co.kr", "www.sonypictures.co.kr", "www.upi.co.kr",
)


def poster_sources() -> dict[str, dict[str, str]]:
    """file name -> row of posters/SOURCES.md (| file | 작품 | 종류 | 제공 | 공식 경로 | 원본 파일 |)."""
    try:
        lines = POSTER_SOURCES_MD.read_text(encoding="utf-8").splitlines()
    except OSError:
        return {}
    rows = {}
    for line in lines:
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) < 6 or not cells[0].startswith("`"):
            continue
        rows[cells[0].strip("`")] = dict(zip(("work", "kind", "by", "page", "original"), cells[1:6]))
    return rows


def poster_errors(label: object, meta: dict, body: str, alt: str, url: str) -> list[str]:
    name = Path(url).name
    row = poster_sources().get(name)
    if row is None:
        return [f"{label}: poster `{name}` needs a row in posters/SOURCES.md with its official route"]
    errors = []
    if meta.get("topic") != "trending":
        errors.append(f"{label}: official posters are only for film/drama release or original posts (`topic: trending`)")
    if row["kind"] != POSTER_KIND:
        errors.append(f"{label}: posters/SOURCES.md kind for `{name}` must be `{POSTER_KIND}`; stills and actor photos are not allowed")
    for key in ("page", "original"):
        host = re.sub(r"^https?://", "", row[key]).split("/", 1)[0].lower()
        if host not in POSTER_OFFICIAL_HOSTS:
            errors.append(f"{label}: poster `{name}` {key} `{row[key]}` is not an official distributor/KOBIS route")
    caption = POSTER_CAPTION_RE.fullmatch(alt.strip())
    if not caption:
        errors.append(f"{label}: poster caption must read `「작품명」 공식 포스터 — 제공: 배급사명`, got `{alt}`")
    else:
        if caption["work"] != row["work"]:
            errors.append(f"{label}: poster caption work `{caption['work']}` does not match SOURCES.md `{row['work']}`")
        if caption["by"].strip() != row["by"]:
            errors.append(f"{label}: poster caption distributor `{caption['by']}` does not match SOURCES.md `{row['by']}`")
    work = row["work"]
    if work not in meta.get("title", "") or f"「{work}」" not in body.replace(alt, ""):
        errors.append(f"{label}: poster of `{work}` only goes in a post whose title and body introduce that work")
    return errors


def body_photo_sources() -> dict[str, tuple[str, str, str]]:
    """file name -> (source page, credit, licence) from photos/SOURCES.md."""
    try:
        lines = BODY_PHOTO_SOURCES_MD.read_text(encoding="utf-8").splitlines()
    except OSError:
        return {}
    rows = {}
    for line in lines:
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) < 4 or not cells[0].startswith("`"):
            continue
        rows[cells[0].strip("`")] = (cells[1], cells[2], cells[3])
    return rows


def body_photo_errors(label: object, alt: str, url: str) -> list[str]:
    blocked = (
        f"{label}: recommendation body image `{url}` is not allowed; only free-licence photos under "
        f"`{BODY_PHOTO_PREFIX}` with a source row and a `사진: 출처` caption may go in the body "
        "(covers stay in the frontmatter cover set and search cards)"
    )
    if not url.startswith(BODY_PHOTO_PREFIX) or url.startswith(FEATURED_PHOTO_PREFIX):
        return [blocked]
    name = Path(url).name
    row = body_photo_sources().get(name)
    if row is None:
        return [f"{label}: body photo `{name}` needs a row in photos/SOURCES.md (add it through the post's asset manifest)"]
    page, credit, license_name = row
    errors = []
    host = re.sub(r"^https?://", "", page).split("/", 1)[0].lower()
    if host not in BODY_PHOTO_SOURCE_HOSTS:
        errors.append(f"{label}: body photo `{name}` source `{page}` is not an allowed free-licence source")
    if not credit:
        errors.append(f"{label}: body photo `{name}` needs a credit in photos/SOURCES.md")
    if not BODY_PHOTO_LICENSE_RE.search(license_name or ""):
        errors.append(f"{label}: body photo `{name}` licence `{license_name}` is not a free licence (PD, CC0, CC BY, CC BY-SA, 공공누리 1유형, Unsplash, Pexels)")
    if not BODY_PHOTO_CREDIT_RE.search(alt):
        errors.append(f"{label}: body photo `{name}` caption must name the source, e.g. `… — 사진: Wikimedia Commons`")
    return errors


def featured_photo_entries() -> dict[str, dict]:
    try:
        entries = json.loads((FEATURED_PHOTO_DIR / "photos.json").read_text(encoding="utf-8")).get("photos") or []
    except (OSError, ValueError, AttributeError):
        return {}
    return {str(entry.get("file") or "").strip(): entry for entry in entries if isinstance(entry, dict)}


def featured_photo_errors(label: object, photo_url: str) -> list[str]:
    errors: list[str] = []
    if not photo_url.startswith(FEATURED_PHOTO_PREFIX):
        return [f"{label}: frontmatter `photo` must be under `{FEATURED_PHOTO_PREFIX}`, got `{photo_url}`"]
    entry = featured_photo_entries().get(photo_url)
    if entry is None:
        return [f"{label}: frontmatter `photo` `{photo_url}` has no entry in featured/photos.json"]
    for key in FEATURED_PHOTO_REQUIRED_FIELDS:
        if not str(entry.get(key) or "").strip():
            errors.append(f"{label}: featured photo `{photo_url}` is missing `{key}` in photos.json")
    for key in ("file", "file_small"):
        value = str(entry.get(key) or "").strip()
        if value and not (value.startswith(FEATURED_PHOTO_PREFIX) and static_path_exists(value)):
            errors.append(f"{label}: featured photo `{key}` must be an existing file under `{FEATURED_PHOTO_PREFIX}`, got `{value}`")
    license_name = str(entry.get("license") or "").strip()
    if license_name and license_name not in FEATURED_PHOTO_LICENSES:
        errors.append(f"{label}: featured photo license must be one of {sorted(FEATURED_PHOTO_LICENSES)}, got `{license_name}`")
    license_url = str(entry.get("license_url") or "").strip()
    if license_url and not license_url.startswith(FEATURED_PHOTO_LICENSE_URL_PREFIX):
        errors.append(f"{label}: featured photo license_url must start with `{FEATURED_PHOTO_LICENSE_URL_PREFIX}`, got `{license_url}`")
    elif license_url and license_name in FEATURED_PHOTO_LICENSE_URLS:
        canonical = FEATURED_PHOTO_LICENSE_URLS[license_name]
        rest = license_url[len(canonical):] if license_url.startswith(canonical) else None
        if rest is None or not FEATURED_PHOTO_LICENSE_URL_SUFFIX.fullmatch(rest):
            errors.append(f"{label}: featured photo license_url for `{license_name}` must be `{canonical}`, got `{license_url}`")
    source_url = str(entry.get("source_url") or "").strip()
    if source_url and not source_url.startswith(FEATURED_PHOTO_SOURCE_PREFIX):
        errors.append(f"{label}: featured photo source_url must be a Wikimedia Commons file page `{FEATURED_PHOTO_SOURCE_PREFIX}…`, got `{source_url}`")
    sources_md = FEATURED_PHOTO_DIR / "SOURCES.md"
    sources_text = sources_md.read_text(encoding="utf-8") if sources_md.is_file() else ""
    if Path(photo_url).name not in sources_text:
        errors.append(f"{label}: featured photo `{Path(photo_url).name}` needs a row in featured/SOURCES.md")
    return errors


def ranking_entries(registry: Path | None = None) -> dict | None:
    try:
        data = json.loads((registry or BLOG_RANKINGS_JSON).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    entries = data.get("rankings") if isinstance(data, dict) else None
    return entries if isinstance(entries, dict) else None


def ranking_entry_errors(label: object, key: str, entry: object) -> list[str]:
    where = f"{label}: ranking `{key}` in content/blog/_rankings.json"
    if not isinstance(entry, dict):
        return [f"{where} must be an object"]
    errors = [
        f"{where} is missing `{field}`"
        for field in RANKING_REQUIRED_FIELDS
        if not str(entry.get(field) or "").strip()
    ]
    source_url = str(entry.get("source_url") or "").strip()
    if source_url and not source_url.startswith("https://"):
        errors.append(f"{where} needs an https `source_url`, got `{source_url}`")
    for field in ("announced", "checked"):
        value = str(entry.get(field) or "").strip()
        if value:
            try:
                datetime.strptime(value, "%Y-%m-%d")
            except ValueError:
                errors.append(f"{where} `{field}` must be YYYY-MM-DD, got `{value}`")
    items = entry.get("items")
    if not isinstance(items, list) or not items:
        return errors + [f"{where} needs a non-empty `items` list"]
    ranks = []
    for index, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            errors.append(f"{where} item {index} must be an object")
            continue
        rank = item.get("rank")
        ranks.append(rank if isinstance(rank, int) and not isinstance(rank, bool) else None)
        if not str(item.get("title") or "").strip():
            errors.append(f"{where} item {index} needs a non-empty `title`")
        if not isinstance(item.get("ebook"), bool):
            errors.append(f"{where} item {index} needs a boolean `ebook` (soulib search result on `checked`)")
        votes = item.get("votes")
        if votes is not None and (not isinstance(votes, int) or isinstance(votes, bool) or votes < 0):
            errors.append(f"{where} item {index} `votes` must be a reported whole number or omitted")
    if ranks != list(range(1, len(items) + 1)):
        errors.append(f"{where} ranks must run exactly 1..{len(items)} in source order, got {ranks}")
    return errors


def titles_close(left: str, right: str) -> bool:
    a, b = compact_text(left), compact_text(right)
    if not a or not b:
        return False
    if a == b:
        return True
    if min(len(a), len(b)) >= 2 and (a in b or b in a):
        return True
    return difflib.SequenceMatcher(None, a, b).ratio() >= 0.8


def topic_format_errors(label: object, meta: dict[str, str], search_entries: list[dict], registry: Path | None = None) -> list[str]:
    errors: list[str] = []
    topic = meta.get("topic", "")
    for field, allowed_topic in FORMAT_FIELD_TOPICS.items():
        value = meta.get(field, "")
        if not value:
            continue
        if topic != allowed_topic:
            errors.append(f"{label}: `{field}:` is only for topic `{allowed_topic}` posts (this post is `{topic or 'none'}`)")
        if len(value) > FORMAT_FIELD_MAX_CHARS:
            errors.append(f"{label}: `{field}:` must be {FORMAT_FIELD_MAX_CHARS} characters or fewer, got {len(value)}")
    # Format fields are optional; the source itself must be linked in the body,
    # so `pick_source:` is not forced (avoids repeating the same fact on screen).

    key = meta.get("ranking", "")
    if not key:
        return errors
    entries = ranking_entries(registry)
    if entries is None:
        return errors + [f"{label}: `ranking: {key}` needs a readable content/blog/_rankings.json with a `rankings` object"]
    if key not in entries:
        return errors + [f"{label}: `ranking: {key}` is not a key in content/blog/_rankings.json"]
    entry = entries[key]
    errors.extend(ranking_entry_errors(label, key, entry))
    items = entry.get("items") if isinstance(entry, dict) else None
    ranked_titles = [
        str(item.get("title") or "").strip()
        for item in items or []
        if isinstance(item, dict) and str(item.get("title") or "").strip()
    ]
    card_titles = {entry_["parts"][0] for entry_ in search_entries if entry_["parts"] and entry_["parts"][0]}
    for title in ranked_titles:
        if title in card_titles:
            continue
        near = sorted(card for card in card_titles if titles_close(title, card) and card not in ranked_titles)
        if near:
            errors.append(
                f"{label}: ranking `{key}` title `{title}` and search card `{near[0]}` must match exactly "
                "(use the source's title in both places)"
            )
    return errors


def tokens(text: str) -> set[str]:
    return {
        token
        for token in re.findall(r"[0-9A-Za-z가-힣]{2,}", text.lower())
        if token not in {"soulib", "https", "http", "www"}
    }


def repeated_sentences(body: str) -> set[str]:
    """Normalized sentences long enough to count as copy-paste boilerplate."""
    text = re.sub(r"^\s*\[\[soulib-search:[^\]]+\]\]\s*$", "", body, flags=re.MULTILINE)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"[*=`#>]", "", text)
    out = set()
    for sentence in re.split(r"(?<=[.!?다요])\s+", text):
        norm = re.sub(r"\s+", "", sentence)
        if len(norm) >= 28:
            out.add(norm)
    return out


def token_similarity(left: str, right: str) -> float:
    left_tokens = tokens(left)
    right_tokens = tokens(right)
    if not left_tokens or not right_tokens:
        return 0.0
    return len(left_tokens & right_tokens) / len(left_tokens | right_tokens)


def compact_text(text: str) -> str:
    return re.sub(r"[^0-9a-z가-힣]", "", text.lower())


def load_post(path: Path) -> tuple[dict[str, str], str]:
    return parse_frontmatter(path.read_text(encoding="utf-8"))


def all_post_paths() -> list[Path]:
    return sorted(path for path in BLOG_DIR.glob("*.md") if not path.name.startswith("_"))


def validate_post(path: Path, strict: bool, all_paths: list[Path]) -> list[str]:
    errors: list[str] = []
    meta, body = load_post(path)
    label = path.relative_to(ROOT_DIR)

    if not re.fullmatch(r"[0-9a-z][0-9a-z-]*\.md", path.name):
        errors.append(f"{label}: filename must be lowercase English slug ending in .md")

    for key in REQUIRED_FRONTMATTER:
        if not meta.get(key):
            errors.append(f"{label}: missing frontmatter `{key}`")

    if meta.get("category_slug") and meta["category_slug"] not in ALLOWED_CATEGORY_SLUGS:
        errors.append(f"{label}: category_slug must be one of {sorted(ALLOWED_CATEGORY_SLUGS)}")
    if meta.get("category_slug") == "recommendations" and meta.get("topic") not in ALLOWED_BOOK_TOPICS:
        errors.append(f"{label}: book posts need `topic:` one of {sorted(ALLOWED_BOOK_TOPICS)} (trending=그날 이슈, awards=수상작·베스트셀러, celebrity=유명인 추천, themes=상황·계절·방학 등)")

    if meta.get("date"):
        try:
            datetime.strptime(meta["date"], "%Y-%m-%d")
        except ValueError:
            errors.append(f"{label}: date must be YYYY-MM-DD")

    if len(meta.get("description", "")) < 25:
        errors.append(f"{label}: description is too short to explain the post value")

    min_chars = STRICT_MIN_BODY_CHARS if strict else BASELINE_MIN_BODY_CHARS
    chars = body_char_count(body)
    if chars < min_chars:
        errors.append(f"{label}: body is too short ({chars} chars, minimum {min_chars})")

    attribution = re.search(
        r"\]\([^)]+\)\s*(?:에|의)?\s*따르면|\]\([^)]+\)\s*(?:이|가|은|는)?\s*(?:전했|보도했|밝혔)|같은 기사에 따르면",
        body,
    )
    if attribution:
        errors.append(
            f"{label}: source attribution phrase `{attribution.group(0)[-12:]}` — link the fact itself instead of '매체에 따르면'"
        )

    headings = re.findall(r"^##\s+", body, flags=re.MULTILINE)
    if strict and len(headings) < 5:
        errors.append(f"{label}: strict posts need at least 5 `##` sections")

    if strict and not re.search(r"\*\*[^*]+\*\*", body):
        errors.append(f"{label}: strict posts need concrete bolded actions")

    if strict and not re.search(r"==[^=]+==", body):
        errors.append(f"{label}: strict posts need at least one highlighted caveat")

    # Library/Soulib notices are rendered by the page template (verified-books note,
    # borrow buttons, closing box). Body copy should not repeat them for SEO.
    if meta.get("category_slug") == "recommendations":
        keyword_hits = len(re.findall(r"서울\s*(?:공공\s*)?전자도서관", body))
        if keyword_hits > 3:
            errors.append(f"{label}: '서울 (공공) 전자도서관' appears {keyword_hits} times in body (max 3) — reads as SEO filler")
        soulib_hits = body.count("Soulib")
        if soulib_hits > 2:
            errors.append(f"{label}: 'Soulib' appears {soulib_hits} times in a recommendation body (max 2)")

    for phrase in GLOBAL_BANNED_PHRASES:
        if phrase in body:
            errors.append(f"{label}: blog copy must not contain forced guidance phrase `{phrase}`")

    if re.search(r"\b(TODO|TBD|FIXME)\b", body, flags=re.IGNORECASE):
        errors.append(f"{label}: contains placeholder TODO/TBD/FIXME")

    if re.search(r"^\s*\|", body, flags=re.MULTILINE):
        errors.append(f"{label}: table syntax is not supported by the renderer")

    if re.search(r"^\s*\d+\.\s+", body, flags=re.MULTILINE):
        errors.append(f"{label}: numbered lists are not supported by the blog renderer")

    if re.search(r"<[^>]+>", body):
        errors.append(f"{label}: raw HTML is not supported in blog posts")

    if REFERENCE_SECTION_HEADING_RE.search(body):
        errors.append(f"{label}: use inline reference links in body copy instead of a bottom reference/source section")

    links = markdown_links(body)
    source_links = [url for _text, url in links if not SITE_PATH_RE.match(url)]
    if strict and meta.get("category_slug") == "guide" and len(source_links) < 2:
        errors.append(f"{label}: strict guide posts need at least two official http(s) source links")
    for _text, url in links:
        if SITE_PATH_RE.match(url):
            continue  # a page on this site, e.g. /libraries or /blog/<slug>
        if not url.startswith(SUPPORTED_BODY_LINK_SCHEMES):
            errors.append(f"{label}: markdown links must use http(s), got `{url}`")
        if url.startswith(("http://www.soulib.kr/blog/", "https://www.soulib.kr/blog/")):
            continue
        if strict and "soulib.kr" not in url and not re.match(r"^https://", url):
            errors.append(f"{label}: strict external source links should use https, got `{url}`")

    image_url = meta.get("image", "")
    if image_url:
        if not frontmatter_image_allowed(image_url):
            errors.append(f"{label}: frontmatter image must be an existing /static/ asset, got `{image_url}`")
        if strict and len(meta.get("image_alt", "")) < 12:
            errors.append(f"{label}: strict posts need specific image_alt text")

    photo_url = meta.get("photo", "")
    if photo_url:
        errors.extend(featured_photo_errors(label, photo_url))

    images = markdown_images(body)
    posters = [(alt, url) for alt, url in images if url.startswith(POSTER_PREFIX)]
    images = [(alt, url) for alt, url in images if not url.startswith(POSTER_PREFIX)]
    for alt, url in posters:
        if not static_path_exists(url):
            errors.append(f"{label}: poster must be an existing /static/ asset, got `{url}`")
        errors.extend(poster_errors(label, meta, body, alt, url))
    if len(posters) > 1:
        errors.append(f"{label}: one official poster per post at most")
    for alt, url in images:
        if not static_path_exists(url):
            errors.append(f"{label}: body image must be an existing /static/ asset, got `{url}`")
        if strict and len(alt.strip()) < 12:
            errors.append(f"{label}: strict body images need specific alt/caption text")

    image_paths = [image_url, *[url for _alt, url in images]]
    if path.name != "sf-ebook-starter-recommendations.md":
        for url in image_paths:
            if "project-hail-mary" in url:
                errors.append(f"{label}: posts not specifically about Project Hail Mary must not reuse Project Hail Mary screenshots")

    malformed_search_blocks = [
        line.strip()
        for line in body.splitlines()
        if "[[soulib-search:" in line and not SOULIB_SEARCH_BLOCK_RE.fullmatch(line.strip())
    ]
    for line in malformed_search_blocks:
        errors.append(f"{label}: malformed Soulib search card syntax `{line}`")

    search_entries = soulib_search_entries(body)
    search_blocks = [entry["parts"] for entry in search_entries]
    for parts in search_blocks:
        if len(parts) < 3 or not all(parts[:3]):
            errors.append(f"{label}: Soulib search cards need title, meta, and note fields")
        if len(parts) >= 4 and parts[3] and compact_text(parts[3]) != compact_text(parts[0]):
            errors.append(
                f"{label}: Soulib search card `{parts[0]}` must use a title-only fallback query, "
                "not a title+author query"
            )
    errors.extend(topic_format_errors(label, meta, search_entries))
    if strict and str(meta.get("date") or "") >= HUMANIZE_REQUIRED_FROM and path.stem not in humanized_slugs():
        errors.append(
            f"{label}: run the humanize-korean skill (diagnose → rewrite → verify_gates) and record it with "
            "`python3 scripts/record_humanize_run.py --slug <slug> --run-dir _workspace/<run_id> --change-rate <x> --verdict <0|1>` before publishing"
        )
    if strict and meta.get("category_slug") == "recommendations":
        recommendation_title = meta.get("title", "")
        if meta.get("topic") == "celebrity":
            # "OOO 추천 책" is exactly what readers search for a person's picks; allow it once.
            recommendation_title = re.sub(r"추천\s*(?:책|도서)", "", recommendation_title, count=1)
        if re.search(r"(?:전자책\s*)?추천(?:\s*\d+권)?", recommendation_title):
            errors.append(f"{label}: recommendation title should not read like an SEO keyword list")
        bad_heading = RECOMMENDATION_BANNED_HEADING_RE.search(body)
        if bad_heading:
            errors.append(f"{label}: recommendation headings should use book titles, not numbered candidate labels `{bad_heading.group(0).strip()}`")
        for phrase in RECOMMENDATION_BANNED_PHRASES:
            if phrase in body:
                errors.append(f"{label}: strict recommendation posts must not contain `{phrase}`")
        for pattern, message in RECOMMENDATION_BANNED_PATTERNS:
            if pattern.search(body):
                errors.append(f"{label}: {message}")
        if len(search_blocks) < 3:
            errors.append(f"{label}: strict recommendation posts need at least 3 Soulib search cards")
        for entry in search_entries:
            title = entry["parts"][0] if entry["parts"] else ""
            if title in RECOMMENDATION_BANNED_SEARCH_CARD_TITLES:
                errors.append(
                    f"{label}: search card `{title}` is not an approved searchable title. "
                    f"{RECOMMENDATION_BANNED_SEARCH_CARD_TITLES[title]}"
                )
        if not image_url:
            errors.append(f"{label}: strict recommendation posts need a frontmatter representative image")
        elif not RECOMMENDATION_HERO_RE.fullmatch(image_url):
            errors.append(
                f"{label}: strict recommendation representative image must use "
                f"`/static/img/blog/recommendations/<topic>/hero-cover-set.png`, got `{image_url}`"
            )
        if not image_url and not images:
            errors.append(f"{label}: strict recommendation posts need a real visual asset")
        for alt, url in images:
            errors.extend(body_photo_errors(label, alt, url))
        if len(images) > BODY_PHOTO_MAX_PER_POST:
            errors.append(f"{label}: recommendation posts may carry at most {BODY_PHOTO_MAX_PER_POST} body photos")
        if max_consecutive_search_cards(body) > 2:
            errors.append(f"{label}: recommendation search cards must be placed near each book section, not grouped in a top card pile")
        for entry in search_entries:
            title = entry["parts"][0] if entry["parts"] else ""
            if not title:
                continue
            cover_path = BLOG_SEARCH_CARD_COVERS.get(title)
            if not cover_path or not static_path_exists(cover_path):
                errors.append(
                    f"{label}: search card `{title}` needs a local cover mapping in "
                    "`web/blog_posts.py` BLOG_SEARCH_CARD_COVERS before publishing"
                )
            start = max(0, entry["offset"] - 900)
            end = min(len(body), entry["offset"] + 1100)
            nearby = SOULIB_SEARCH_BLOCK_RE.sub("", body[start:end])
            if compact_text(title) not in compact_text(nearby):
                errors.append(f"{label}: search card `{title}` is not close enough to matching book discussion")

    if strict and any(word in body for word in ("모든 도서관", "무조건", "반드시 대출", "자동으로 대출")):
        errors.append(f"{label}: strict post contains risky absolute wording")

    title_key = re.sub(r"\s+", "", meta.get("title", "").lower())
    for other_path in all_paths:
        if other_path == path:
            continue
        other_meta, other_body = load_post(other_path)
        other_title_key = re.sub(r"\s+", "", other_meta.get("title", "").lower())
        if title_key and title_key == other_title_key:
            errors.append(f"{label}: duplicate title with {other_path.relative_to(ROOT_DIR)}")
        if strict and token_similarity(body, other_body) >= 0.45:
            errors.append(f"{label}: too similar to existing post {other_path.relative_to(ROOT_DIR)}")
        shared = repeated_sentences(body) & repeated_sentences(other_body)
        if shared:
            sample = next(iter(shared))[:40]
            errors.append(
                f"{label}: shares boilerplate sentence with {other_path.relative_to(ROOT_DIR)} (`{sample}…`)"
            )

    return errors


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Validate Soulib blog Markdown quality.")
    parser.add_argument("paths", nargs="*", help="Specific blog markdown files to validate.")
    parser.add_argument("--strict", action="store_true", help="Apply automated-publishing quality gates.")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.paths:
        paths = [Path(path).resolve() for path in args.paths]
    else:
        paths = all_post_paths()
    all_paths = all_post_paths()
    errors: list[str] = []
    for path in paths:
        if not path.exists():
            errors.append(f"{path}: file does not exist")
            continue
        if path.parent != BLOG_DIR.resolve():
            errors.append(f"{path}: file must be directly under content/blog")
            continue
        errors.extend(validate_post(path, args.strict, all_paths))

    if errors:
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        return 1
    mode = "strict" if args.strict else "baseline"
    print(f"blog_quality_check: ok ({mode}, {len(paths)} post(s))")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
