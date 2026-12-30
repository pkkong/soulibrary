import re
import copy
import html
import json
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from markupsafe import escape
from html.parser import HTMLParser
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import quote
from unittest.mock import patch


ROOT_DIR = Path(__file__).resolve().parents[1]
WEB_DIR = ROOT_DIR / "web"
STATIC_DIR = ROOT_DIR / "public" / "static"
sys.path.insert(0, str(WEB_DIR))

# Keep smoke tests DB-free and fast unless the caller explicitly sets values.
os.environ.setdefault("LIVE_SEARCH_TOTAL_TIMEOUT", "1.0")
os.environ.setdefault("LIVE_SEARCH_LIBRARY_TIMEOUT", "0.8")
os.environ.setdefault("SHARED_SHELVES_STORAGE", "json")
os.environ.setdefault("SHARED_SHELVES_FILE", str(ROOT_DIR / "data" / "_tmp_smoke_shared_shelves.json"))

import app_search  # noqa: E402
import db as db_module  # noqa: E402
from app_search import app  # noqa: E402
import blog_comments  # noqa: E402
import report_routes  # noqa: E402
import seo_books  # noqa: E402
import seo_opportunity_planner as seo_planner  # noqa: E402
import status_api_routes  # noqa: E402
import live_search_routes  # noqa: E402
import live_search.service as live_service  # noqa: E402
import live_search.cache as live_cache  # noqa: E402
from live_search.cache import TTLMemoryCache  # noqa: E402
from live_search.connectors.legacy import DobongKyoboConnector  # noqa: E402
from live_search.connectors.bookers import BookersConnector  # noqa: E402
from live_search.models import LiveSearchResult  # noqa: E402
from live_search.normalizer import merge_live_results, normalize_author, normalize_title_for_group  # noqa: E402
from live_search.service import _result_matches_query  # noqa: E402
from blog_posts import get_blog_categories, get_blog_posts  # noqa: E402


def assert_response(client, path, expected_status=200):
    response = client.get(path)
    if response.status_code != expected_status:
        body = response.get_data(as_text=True)[:500]
        raise AssertionError(f"{path} returned {response.status_code}, expected {expected_status}: {body}")
    return response


class ImgSrcParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.srcs = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() == "img":
            attr_map = dict(attrs)
            self.srcs.append(attr_map.get("src", ""))


class BlogPrimaryListParser(HTMLParser):
    VOID_TAGS = {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }

    def __init__(self):
        super().__init__()
        self.cards = []
        self._in_primary = False
        self._primary_depth = 0
        self._in_card = False
        self._card_depth = 0
        self._current = None

    @staticmethod
    def _classes(attrs):
        attr_map = dict(attrs)
        return set((attr_map.get("class") or "").split()), attr_map

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        classes, attr_map = self._classes(attrs)
        starts_primary = tag == "section" and "blog-primary-list" in classes
        if starts_primary:
            self._in_primary = True
            self._primary_depth = 1
        elif self._in_primary and tag not in self.VOID_TAGS:
            self._primary_depth += 1

        if not self._in_primary:
            return

        starts_card = tag == "a" and bool(
            classes & {"blog-row", "blog-card", "blog-feature-card", "blog-discovery", "blog-issue-card", "blog-person-card", "blog-award-card"}
        )
        if starts_card:
            self._in_card = True
            self._card_depth = 1
            self._current = {
                "href": attr_map.get("href", ""),
                "date": "",
                "text_parts": [],
            }
        elif self._in_card and tag not in self.VOID_TAGS:
            self._card_depth += 1

        if self._in_card and tag == "time" and self._current is not None:
            self._current["date"] = attr_map.get("datetime", "")

    def handle_endtag(self, tag):
        tag = tag.lower()
        if self._in_card and tag not in self.VOID_TAGS:
            self._card_depth -= 1
            if self._card_depth == 0:
                text = " ".join(" ".join(self._current.get("text_parts", [])).split())
                self.cards.append(
                    {
                        "href": self._current.get("href", ""),
                        "date": self._current.get("date", ""),
                        "text": text,
                    }
                )
                self._in_card = False
                self._current = None

        if self._in_primary and tag not in self.VOID_TAGS:
            self._primary_depth -= 1
            if self._primary_depth <= 0:
                self._in_primary = False

    def handle_data(self, data):
        if self._current is not None:
            text = data.strip()
            if text:
                self._current["text_parts"].append(text)


def image_sources(html):
    parser = ImgSrcParser()
    parser.feed(html)
    return parser.srcs


def assert_blog_topic_links(body, path, categories):
    """List pages show every topic once, up top, with the current one marked."""
    topics = re.search(r'<nav class="blog-topics"[^>]*>(.*?)</nav>', body, re.S)
    if not topics:
        raise AssertionError(f"{path} should render topic links")
    hrefs = re.findall(r'href="([^"]+)"', topics.group(1))
    expected = ["/blog"] + [f"/blog/category/{category['slug']}" for category in categories]
    if hrefs != expected:
        raise AssertionError(f"{path} topic links should be {expected}, got {hrefs}")
    current = re.findall(r'href="([^"]+)" class="is-active" aria-current="page"', topics.group(1))
    if current != [path]:
        raise AssertionError(f"{path} should mark only itself as the current topic, got {current}")
    if body.count('class="blog-topics"') != 1:
        raise AssertionError(f"{path} should show topic links in one place")


def blog_primary_cards(html):
    parser = BlogPrimaryListParser()
    parser.feed(html)
    return parser.cards


def assert_blog_home_sections(body, posts):
    from blog_posts import keep_particles

    feature_count = min(3, len(posts))
    remainder = posts[feature_count:]
    topic_posts = []
    for topic in ("trending", "celebrity", "awards"):
        post = next((post for post in remainder if post.get("topic") == topic), None)
        if post:
            topic_posts.append(post)
    selected = {post["slug"] for post in topic_posts}
    recent = [post for post in remainder if post["slug"] not in selected]
    expected = [f"/blog/{post['slug']}" for post in [*posts[:feature_count], *topic_posts, *recent]]
    primary = body.split('class="blog-primary-list"', 1)[1].split("</section>", 1)[0]
    if [card["href"] for card in blog_primary_cards(body)] != expected or re.findall(r'href="(/blog/[^"/?#]+)"', primary) != expected:
        raise AssertionError("blog home should link each article once, with the newest carousel, three eligible topics and chronological remainder")

    discovery = re.search(r'<ul class="blog-discoveries"[^>]*>(.*?)</ul>', primary, re.S)
    if bool(discovery) != bool(topic_posts):
        raise AssertionError("blog home should only show a topic list when posts remain eligible after the carousel")
    if discovery:
        for post in topic_posts:
            card = discovery[1].split(f'<a class="blog-discovery" href="/blog/{post["slug"]}">', 1)[1].split("</a>", 1)[0]
            if f'<span class="blog-discovery-topic">{escape(post["category"])}</span>' not in card or f'<strong class="blog-discovery-title">{keep_particles(str(escape(post["title"])))}</strong>' not in card:
                raise AssertionError(f"topic pick {post['slug']} should show its existing topic label and full article title")
            cover = next((book["cover"] for book in post["books"] if book.get("cover")), "")
            photo = post.get("photo")
            image = post.get("image") or ""
            if photo and (post["topic"] != "awards" or not cover):
                expected_image = photo["file_small"]
                if f'object-position: {photo["focus"]}' not in card:
                    raise AssertionError(f"topic pick {post['slug']} should use the photo's configured focus")
            else:
                expected_image = cover or (image if post["image_is_external"] or not image else f"{image}?v=20261218g")
            if image_sources(card) != ([expected_image] if expected_image else []):
                raise AssertionError(f"topic pick {post['slug']} should use one photo or relevant cover when available")
            if expected_image and ('alt=""' not in card or 'loading="lazy"' not in card):
                raise AssertionError(f"topic pick {post['slug']} should lazy-load its decorative thumb")
            if any(token in card for token in ("<time", "blog-row-desc", "사진 출처", "blog-feature-label")):
                raise AssertionError(f"topic pick {post['slug']} should not repeat date, summary, photo credit or badge")

    recent_list = re.search(r'<h2 class="blog-recent-heading">최근 글</h2>\s*<ul class="blog-rows">(.*?)</ul>', primary, re.S)
    if bool(recent_list) != bool(recent):
        raise AssertionError("blog home should render the recent heading only with remaining rows")
    if recent_list:
        recent_html = recent_list[1]
        if "blog-row-desc" in recent_html or 'class="blog-month"' not in recent_html:
            raise AssertionError("recent rows should keep their month labels without their summaries")
        rendered_dates = [card["date"] for card in blog_primary_cards(f'<section class="blog-primary-list">{recent_html}</section>')]
        if rendered_dates != [post.get("date", "") for post in recent]:
            raise AssertionError("recent rows should keep their original dates")


def assert_blog_topic_formats(client, posts):
    """Check the issue cards, portrait cards and awards cover strips."""
    from blog_posts import keep_particles

    trending = [post for post in posts if post.get("topic") == "trending"]
    body = assert_response(client, "/blog/category/trending").get_data(as_text=True)
    if trending:
        expected = [post["slug"] for post in sorted(trending, key=lambda post: post.get("date") or "", reverse=True)]
        slugs = re.findall(r'<a class="blog-issue-card" href="/blog/([^"]+)"', body)
        if slugs != expected:
            raise AssertionError(f"trending should show every issue as one card, newest first ({len(expected)}), got {len(slugs)}: {slugs[:4]}")
        if body.count('class="blog-issue-card"') != len(trending) or body.count('class="blog-issue-media ') != len(trending):
            raise AssertionError("each trending card should have exactly one picture frame")
        cards = body.split('<a class="blog-issue-card" href="/blog/')[1:]
        for index, (post, chunk) in enumerate(zip(sorted(trending, key=lambda post: post.get("date") or "", reverse=True), cards)):
            card = chunk.split("</a>", 1)[0]
            if "<a " in card:
                raise AssertionError(f"trending card for {post['slug']} should be one link with nothing linked inside")
            if card.index("blog-issue-media") > card.index("blog-issue-title"):
                raise AssertionError(f"trending card for {post['slug']} should put the picture above the title")
            imgs = re.findall(r"<img [^>]*>", card)
            if len(imgs) != 1 or ' width="' not in imgs[0] or ' height="' not in imgs[0]:
                raise AssertionError(f"trending card for {post['slug']} should have one sized picture")
            if index == 0:
                if 'fetchpriority="high"' not in imgs[0] or 'loading="lazy"' in imgs[0]:
                    raise AssertionError("the first trending card picture should load eagerly with high priority")
            elif 'loading="lazy"' not in imgs[0] or 'decoding="async"' not in imgs[0] or "fetchpriority" in imgs[0]:
                raise AssertionError(f"trending card for {post['slug']} should load its picture lazily")
            photo = post.get("photo")
            if photo:
                if f'src="{photo["file_small"]}"' not in imgs[0] or f'object-position: {photo["focus"]}' not in imgs[0]:
                    raise AssertionError(f"trending card for {post['slug']} should show its small photo at the photo's focus")
                if photo["file"] in card.split("<img", 1)[1] or 'media="(min-width: 640px)"' not in card:
                    raise AssertionError(f"trending card for {post['slug']} should keep the full photo out of the mobile image")
            elif post.get("image") and f'src="{post["image"]}' not in imgs[0]:
                raise AssertionError(f"trending card for {post['slug']} without a photo should fall back to its cover set")
            if "blog-issue-title" not in card or (post.get("date") and f'datetime="{post["date"]}"' not in card):
                raise AssertionError(f"trending card for {post['slug']} should show its title and date")
            if post.get("description") and "blog-issue-desc" not in card:
                raise AssertionError(f"trending card for {post['slug']} should show its short description")
            if any(token in card for token in ("사진 출처", "photo-credit", "이용 조건", "blog-feature-label", "최신 글")) or re.search(r"책 \d+권", card):
                raise AssertionError(f"trending card for {post['slug']} should not show photo credits, badges or the book count")
    if any(token in body for token in ('class="blog-lead', 'class="blog-news', "사진 출처")):
        raise AssertionError("trending should drop the old lead and rows and keep photo credits on the posts only")
    if "지난 이슈" in body or 'class="blog-list-heading"' in body or 'class="blog-row"' in body:
        raise AssertionError("trending should not label the rows with a vague heading or fall back to the plain list")

    celebrity = [post for post in posts if post.get("topic") == "celebrity"]
    body = assert_response(client, "/blog/category/celebrity").get_data(as_text=True)
    if len(re.findall(r'<a class="blog-person-card(?: has-portrait| has-covers)?"', body)) != len(celebrity) or 'class="blog-row"' in body:
        raise AssertionError("celebrity should list every post as one person card, not as rows")
    if any(token in body for token in ("blog-person-book", "blog-person-name", "blog-photo-credit", "blog-photo-source", "사진 출처")):
        raise AssertionError("celebrity listing should not show separate names or photo credits")
    for post in celebrity:
        photo = post.get("photo")
        covers = [book["cover"] for book in post.get("books") or [] if book.get("cover")]
        if not photo and not covers:
            raise AssertionError(f"celebrity post {post['slug']} needs a checked photo or a book cover for its card")
        card_class = "blog-person-card has-portrait" if photo else "blog-person-card has-covers"
        card = body.split(f'<a class="{card_class}" href="/blog/{post["slug"]}"', 1)
        if len(card) != 2:
            raise AssertionError(f"celebrity card for {post['slug']} should be one link to its post")
        card_html = card[1].split("</a>", 1)[0]
        if f'<strong class="blog-person-title">{keep_particles(str(escape(post["title"])))}</strong>' not in card_html or "<time" in card_html:
            raise AssertionError(f"celebrity card for {post['slug']} should show its exact article title without a date")
        if image_sources(card_html) != ([photo["file_thumb"]] if photo else [covers[0]] * 2):
            raise AssertionError(f"celebrity card for {post['slug']} should show only its portrait, or its first book cover when there is no portrait")
        if photo:
            if 'class="blog-person-portrait"' not in card_html or f'object-position: {photo["focus"]}' not in card_html:
                raise AssertionError(f"celebrity card for {post['slug']} should use the portrait's registered focus")
            assert_response(client, photo["file_thumb"])
    css = (STATIC_DIR / "css" / "search.css").read_text(encoding="utf-8")
    # The shade behind the title fades in; a flat band cuts the picture (2026-12-17 to 12-21).
    shade = re.search(r"\.blog-person-card:is\(\.has-portrait, \.has-covers\) \.blog-person-title::before \{([^}]*)\}", css)
    if not shade or "linear-gradient(to bottom, transparent" not in shade.group(1):
        raise AssertionError("celebrity card titles should sit on a soft shade, not a flat band")
    people_rules = re.findall(r"\.blog-people\s*\{([^}]*)\}", css)
    columns = [value.strip() for rule in people_rules for value in re.findall(r"grid-template-columns\s*:\s*([^;]+)", rule)]
    if columns != ["minmax(0, 1fr)"]:
        raise AssertionError(f"celebrity cards should be one column at every width, got grid-template-columns {columns}")
    for path in ("/blog/category/trending", "/blog/category/celebrity", "/blog/category/awards"):
        page = assert_response(client, path).get_data(as_text=True)
        if re.search(r"<a\b[^>]*>(?:(?!</a>).)*<a\b", page, re.S):
            raise AssertionError(f"{path} should not nest links inside cards")

    body = assert_response(client, "/blog/category/awards").get_data(as_text=True)
    awards = [post for post in posts if post.get("topic") == "awards"]
    if any(token in body for token in ("blog-award-subtitle", "blog-rankboard", "blog-rank-num", "blog-rank-list", "blog-list-heading")):
        raise AssertionError("awards list should skip subtitles and ranking boards")
    if re.findall(r'<a class="blog-award-card" href="/blog/([^"]+)"', body) != [post["slug"] for post in awards]:
        raise AssertionError("awards should list every awards post (rankings included) once, newest first")
    from blog_posts import keep_particles
    for post in awards:
        slug = post["slug"]
        title_id = f"award-{slug}"
        heading = f'<h2 class="blog-award-title" id="{title_id}"><a class="blog-award-card" href="/blog/{slug}">{keep_particles(str(escape(post["title"])))}</a></h2>'
        if heading not in body:
            raise AssertionError(f"awards item for {slug} should link to its post from the exact article title")
        item = body.split(heading, 1)[1].split('class="blog-award-title"', 1)[0].lstrip()
        if post.get("date_label") and not item.startswith(f'<time datetime="{post["date"]}">{escape(post["date_label"])}</time>'):
            raise AssertionError(f"awards item for {slug} should show the exact date immediately after the title")
        books = post.get("books") or []
        region = f'<div class="blog-award-strip" role="region" aria-labelledby="{title_id}" tabindex="0">'
        if not books:
            if region in item:
                raise AssertionError(f"awards item for {slug} should omit an empty book strip")
            continue
        if region not in item:
            raise AssertionError(f"awards item for {slug} should put its tiles in a named keyboard-focusable region")
        strip = item.split(region, 1)[1].split("</div>", 1)[0]
        tiles = re.findall(r'<li class="blog-award-book">(.*?)</li>', strip, re.S)
        if len(tiles) != len(books) or re.search(r"<a\b|tabindex", strip):
            raise AssertionError(f"awards item for {slug} should show every book and use one tab stop for the strip")
        for book, tile in zip(books, tiles):
            title = f'<strong class="blog-award-book-title">{escape(book["title"])}</strong>'
            author = f'<span class="blog-award-book-author">{escape(book["author"])}</span>'
            if title not in tile or author not in tile or image_sources(tile) != ([book["cover"]] if book.get("cover") else []):
                raise AssertionError(f"awards item for {slug} should preserve the cover, exact title and author for {book['title']}")
    with open(ROOT_DIR / "content" / "blog" / "_rankings.json", encoding="utf-8") as f:
        registered = json.load(f).get("rankings") or {}
    for post in (post for post in awards if post.get("ranking")):
        board = post["ranking"]
        source_items = registered[board["key"]]["items"]
        post_body = assert_response(client, f"/blog/{post['slug']}").get_data(as_text=True)
        if post_body.count('class="blog-rankboard"') != 1:
            raise AssertionError(f"{post['slug']} should show its ranking board once")
        post_board = post_body.split('class="blog-rankboard"', 1)[1].split("</section>", 1)[0]
        numbers = [int(n) for n in re.findall(r'<span class="blog-rank-num" aria-hidden="true">(\d+)</span>', post_board)]
        if numbers != [int(item["rank"]) for item in source_items]:
            raise AssertionError(f"ranking board {board['key']} should keep the registered ranks, got {numbers}")
        titles = re.findall(r'class="blog-rank-title"[^>]*>([^<]+)<', post_board)
        if titles != [escape(item["title"]) for item in source_items]:
            raise AssertionError(f"ranking board {board['key']} should list titles in the registered order")
        if "<details" in post_board or board["source_url"] not in post_board or "soulib 검색 기준" not in post_board:
            raise AssertionError("ranked post should show its whole board with its source and dated soulib check")
        if f'<h2 class="sr-only" id="rank-{board["key"]}">' not in post_board or "blog-rankboard-kicker" in post_board or "blog-rankboard-post" in post_board:
            raise AssertionError("ranked post board should not repeat the post title above it")
        if "blog-verified-note" in post_body or "blog-post-kicker" in post_body:
            raise AssertionError("ranked post should leave the dated scope to the board foot and skip the title kicker")
        if "전자책 못 찾음" not in post_board and not all(item["ebook"] for item in board["items"]):
            raise AssertionError("books without an e-book keep their rank and say so")
        for item in board["items"]:
            if item["anchor"] and f'href="#{item["anchor"]}"' not in post_body:
                raise AssertionError(f"ranked post board should jump to the {item['title']} section")
            if not item["ebook"] and not item["anchor"] and f'>{escape(item["title"])}</a>' in post_board:
                raise AssertionError(f"{item['title']} has no e-book and should not be a link")

    for post in celebrity:
        post_body = assert_response(client, f"/blog/{post['slug']}").get_data(as_text=True)
        if "blog-post-kicker is-person" in post_body or "소개한 책" in post_body.split("</header>", 1)[0]:
            raise AssertionError(f"{post['slug']} should not repeat the person or book count above the title")
    search_body = assert_response(client, f"/blog?blog_q={quote('추천')}").get_data(as_text=True)
    if any(token in search_body for token in ('class="blog-issue-card"', 'blog-person-card', 'class="blog-award-card"', 'class="blog-rankboard"', 'class="blog-month"', 'class="blog-discoveries"', 'class="blog-recent-heading"')):
        raise AssertionError("blog search results should keep the plain list")
    all_body = assert_response(client, "/blog").get_data(as_text=True)
    if 'class="blog-month"' not in all_body or 'class="blog-rankboard"' in all_body:
        raise AssertionError("the all-posts list should group rows by month and keep boards inside their posts")


def assert_blog_featured_photos(client, posts):
    """Opt-in featured photos: the credit sits only under the photo inside the post (#photo-credit)."""
    photo_posts = [post for post in posts if post.get("photo")]
    expected = {"park-jungmin-recommended-books", "hope-netflix-alien-contact-books"}
    if not expected.issubset({post["slug"] for post in photo_posts}):
        raise AssertionError("featured photos should load for the opted-in posts")
    blog_body = assert_response(client, "/blog").get_data(as_text=True)
    list_paths = ["/blog", f"/blog?blog_q={quote('추천')}"] + [f"/blog/category/{topic['slug']}" for topic in get_blog_categories([])]
    for path in list_paths:
        page = assert_response(client, path).get_data(as_text=True)
        if "사진 출처" in page or "blog-photo-source" in page or "blog-photo-credit" in page or 'id="photo-credit"' in page:
            raise AssertionError(f"{path} should not show photo credits or source links; they live in each post")
    for post in photo_posts:
        photo = post["photo"]
        post_body = assert_response(client, f"/blog/{post['slug']}").get_data(as_text=True)
        figure = re.search(r'<figure class="blog-post-photo[^"]*" id="photo-credit">(.*?)</figure>', post_body, re.S)
        if not figure or post_body.count('id="photo-credit"') != 1:
            raise AssertionError(f"{post['slug']} should show its photo once at #photo-credit")
        figure_html = figure.group(1)
        if photo["file"] not in figure_html or "blog-cover-fan" not in post_body:
            raise AssertionError(f"{post['slug']} should keep the book cover fan next to the photo")
        caption = figure_html.split("<figcaption>", 1)[1].split("</figcaption>", 1)[0] if "<figcaption>" in figure_html else ""
        if f'<a href="{escape(photo["source_url"])}" rel="noopener">사진 {escape(photo["credit"])}</a>' not in caption:
            raise AssertionError(f"{post['slug']} credit should name the creator, linking the original")
        terms = re.search(r'<details class="blog-photo-terms">\s*<summary>이용 조건</summary>(.*?)</details>', caption, re.S)
        if not terms or f'href="{escape(photo["license_url"])}"' not in terms.group(1) or escape(photo["changes"]) not in terms.group(1):
            raise AssertionError(f"{post['slug']} should fold the licence link and edit note into 이용 조건")
        if caption.find("<details") < caption.find("사진 "):
            raise AssertionError(f"{post['slug']} should show the creator before the 이용 조건 fold")
        for path in (photo["file"], photo["file_small"], photo["file_thumb"]):
            if assert_response(client, path).status_code != 200:
                raise AssertionError(f"featured photo {path} should load")
    if blog_body.count("has-photo") != sum(1 for post in posts[:3] if post.get("photo")):
        raise AssertionError("/blog should mark only cards of opted-in posts as photo cards")
    plain = next(post for post in posts if not post.get("photo") and post.get("books"))
    plain_body = assert_response(client, f"/blog/{plain['slug']}").get_data(as_text=True)
    if "blog-post-photo" in plain_body or 'id="photo-credit"' in plain_body:
        raise AssertionError("posts without an opt-in photo should keep the cover-only top")
    if re.search(r"<a\b[^>]*>(?:(?!</a>).)*<a\b", blog_body, re.S):
        raise AssertionError("/blog should not nest links inside cards")


# Deleted on 2026-12-12: two moved with a 301 to the post that answers the same question, two are gone (404).
BLOG_DELETED_REDIRECTS = {
    "rainy-weekend-page-turner-ebook-recommendations": "/blog/commute-mystery-ebook-recommendations",
    "ebook-search-guide": "/blog/seoul-ebook-library-search-guide",
}
BLOG_DELETED_GONE = ("bestseller-waitlist-alternative-ebooks", "selfhelp-title-fatigue-practical-next-book")


def assert_deleted_blog_posts(client):
    for slug, target in BLOG_DELETED_REDIRECTS.items():
        response = client.get(f"/blog/{slug}")
        location = response.headers.get("Location", "")
        if response.status_code != 301 or not location.endswith(target):
            raise AssertionError(f"/blog/{slug} should 301 to {target}, got {response.status_code} {location}")
        assert_response(client, target)
    for slug in BLOG_DELETED_GONE:
        assert_response(client, f"/blog/{slug}", expected_status=404)
    deleted = tuple(BLOG_DELETED_REDIRECTS) + BLOG_DELETED_GONE
    pages = ["/blog", "/blog/rss.xml", "/sitemap-static.xml"] + [f"/blog/category/{topic['slug']}" for topic in get_blog_categories([])]
    for path in pages:
        body = assert_response(client, path).get_data(as_text=True)
        for slug in deleted:
            if f"/blog/{slug}" in body:
                raise AssertionError(f"{path} should not list the deleted post {slug}")
    for post in get_blog_posts():
        if post["slug"] in deleted:
            raise AssertionError(f"deleted post {post['slug']} is still loaded")


def assert_blog_post_og_url(client, posts):
    slug = posts[0]["slug"]
    body = client.get(f"/blog/{slug}").get_data(as_text=True)
    canonical = re.search(r'<link rel="canonical" href="([^"]+)">', body).group(1)
    assert canonical.endswith(f"/blog/{slug}"), canonical
    assert f'<meta property="og:url" content="{canonical}">' in body, "blog post og:url must be the post address"


def assert_blog_images_load(client):
    posts = get_blog_posts()
    paths = ["/blog", "/blog?category=recommendations"] + [f"/blog/category/{topic}" for topic in ("trending", "awards", "celebrity", "themes", "guide")]
    paths.extend(f"/blog/{post['slug']}" for post in posts)
    failures = []
    seen = set()
    for path in paths:
        body = assert_response(client, path).get_data(as_text=True)
        for src in image_sources(body):
            key = (path, src)
            if key in seen:
                continue
            seen.add(key)
            if re.fullmatch(r"https://i\.ytimg\.com/vi/[A-Za-z0-9_-]{11}/hqdefault\.jpg", src):
                continue  # official video thumbnail served by YouTube itself; not fetchable from the test client
            if not src.startswith("/static/"):
                failures.append(f"{path}: rendered blog image must use /static/, got `{src}`")
                continue
            response = client.get(src)
            content_type = response.headers.get("Content-Type", "")
            if response.status_code != 200 or not response.data:
                failures.append(f"{path}: image `{src}` returned {response.status_code} ({len(response.data)} bytes)")
            elif not (content_type.startswith("image/") or src.endswith(".svg")):
                failures.append(f"{path}: image `{src}` returned unexpected content type `{content_type}`")
    if failures:
        raise AssertionError("Broken blog images:\n" + "\n".join(failures))


def assert_live_search_failure_contract():
    """Keep timeout/cache/singleflight regressions DB-free and off the network."""
    def result(code="mapo", platform="Kyobo_New"):
        return LiveSearchResult(title="회귀검증책", author="작가", publisher="출판사",
                                library_code=code, library_name=code, library_short=code,
                                platform=platform)

    success = [{"errors": [], "error_count": 0, "searched_libraries": 1, "successful_libraries": 1}]
    failure = [{"errors": [{"library_code": "mapo", "error": "search_timeout"}],
                "error_count": 1, "failed_libraries": ["mapo"],
                "searched_libraries": 1, "successful_libraries": 0}]
    with patch.object(live_service, "_CACHE", TTLMemoryCache(600)), \
            patch.object(live_service, "_DETAIL_CACHE", TTLMemoryCache(600)):
        with patch.object(live_service, "_search_libraries", return_value=([], failure)) as upstream:
            for _ in range(2):
                payload = live_service.live_search("실패한검색", "title")
                assert payload["meta"]["partial"] and not payload["meta"]["cache_hit"]
            assert upstream.call_count == 2, "failed empty results must not poison the cache"

        with patch.object(live_service, "_search_libraries", return_value=([result()], failure)):
            payload = live_service.live_search("회귀검증책", "title")
            cached = live_service.live_search("회귀검증책", "title")
            assert payload["items"][0]["counts_partial"] and cached["meta"]["partial"]
            assert cached["meta"]["cache_hit"]
            expiry, _ = next(iter(live_service._CACHE._items.values()))
            assert 0 < expiry - time.time() <= live_service.LIVE_SEARCH_PARTIAL_TTL_SEC

        with patch.object(live_service, "_search_libraries", return_value=([result()], success)):
            limited = live_service.live_search("회귀검증책", "title", libraries_raw="mapo")
            assert limited["meta"]["scope_limited"] and not limited["meta"]["partial"]
            assert live_search_routes._attach_summary_urls(limited, "회귀검증책")["items"][0]["counts_partial"]

        barrier = threading.Barrier(6)
        def fetch(*args, **kwargs):
            time.sleep(0.08)
            return [result()], success

        def search(index):
            barrier.wait(timeout=5)
            return live_service.live_search("동시요청", "title", limit=1, offset=index % 2)

        with patch.object(live_service, "_search_libraries", side_effect=fetch) as upstream:
            with ThreadPoolExecutor(max_workers=6) as executor:
                responses = list(executor.map(search, range(6)))
            assert upstream.call_count == 1, "concurrent identical searches must share one fanout"
        assert all(len(value["items"]) == 1 for value in responses[::2])
        assert all(not value["items"] for value in responses[1::2])
        responses[0]["items"][0]["title"] = "mutated"
        assert responses[2]["items"][0]["title"] == "회귀검증책"
        assert not live_service._INFLIGHT

        barrier = threading.Barrier(6)
        def fail(*args, **kwargs):
            time.sleep(0.08)
            raise RuntimeError("smoke leader failure")

        def failed_search(index):
            barrier.wait(timeout=5)
            try:
                live_service.live_search("실패동시요청", "title")
            except RuntimeError as error:
                return str(error)

        with patch.object(live_service, "_search_libraries", side_effect=fail) as upstream:
            with ThreadPoolExecutor(max_workers=6) as executor:
                failures = list(executor.map(failed_search, range(6)))
            assert upstream.call_count == 1 and failures == ["smoke leader failure"] * 6
        assert not live_service._INFLIGHT, "failed leader must release waiting requests"
        with patch.object(live_service, "_search_libraries", return_value=([], success)):
            assert live_service.live_search("실패동시요청", "title")["total"] == 0

    calls = []
    class Connector:
        def search_library(self, code, cfg, query, field, limit, timeout):
            calls.append(code)
            return []

    with patch.object(live_service, "_connector_for_library", return_value=Connector()):
        live_service._search_libraries("회귀검증책", "title", list(live_service.LIBRARIES), ["YES24"])
    assert len(calls) < len(live_service.LIBRARIES), "fixed incompatible providers should be pruned"
    assert set(live_service.SPECIAL_CONNECTOR_FACTORIES) <= set(calls)
    assert all(code in calls for code, cfg in live_service.LIBRARIES.items()
               if cfg.get("platform") in {"Mixed", "Unknown"})

    release = threading.Event()
    class SlowConnector:
        def search_library(self, *args):
            release.wait(1)
            return []

    try:
        with patch.object(live_service, "LIVE_SEARCH_TOTAL_TIMEOUT", 0.01), \
                patch.object(live_service, "_connector_for_library", return_value=SlowConnector()):
            _, diagnostics = live_service._search_libraries("회귀검증책", "title", ["mapo", "yongsan"], [])
            assert diagnostics[0]["error_count"] == 2 and diagnostics[0]["successful_libraries"] == 0
    finally:
        release.set()

    book = {"title": "회귀검증책", "author": "작가", "counts": {"total": 1}, "libraries": [{"code": "mapo"}]}
    with patch.object(live_search_routes, "live_search", return_value={"items": [book], "meta": {"partial": True}}), \
            patch.object(live_search_routes, "get_cached_live_detail", return_value=None):
        assert live_search_routes._find_complete_live_book(book)["_live_detail_complete"] is False
        payload = app.test_client().get("/api/live_book_detail?title=회귀검증책&author=작가").get_json()
        assert payload["counts_partial"] and payload["book"]["counts_partial"]

    cache = TTLMemoryCache(600, max_items=2)
    cache.set("a", 1)
    cache.set("b", 2)
    cache.set("a", 3)
    assert cache.get("b") == 2 and cache.get("a") == 3


def assert_search_deadline_contract():
    """A short detail budget must neither cancel nor consume ordinary flights."""
    def result():
        return LiveSearchResult(title="시간예산검증책", author="작가", library_code="mapo",
                                library_name="마포", library_short="마포", platform="Kyobo_New")

    success = [{"errors": [], "error_count": 0, "searched_libraries": 1, "successful_libraries": 1}]
    failure = [{"errors": [{"error": "search_timeout"}], "error_count": 1,
                "searched_libraries": 1, "successful_libraries": 0}]
    with patch.object(live_service, "_CACHE", TTLMemoryCache(600)), \
            patch.object(live_service, "_DETAIL_CACHE", TTLMemoryCache(600)):
        with patch.object(live_service, "_search_libraries", return_value=([result()], success)) as upstream:
            complete = live_service.live_search("시간예산검증책", "title", deadline=time.monotonic() + 1)
            assert not complete["meta"]["partial"]
            assert live_service.live_search("시간예산검증책", "title")["meta"]["cache_hit"]
            assert upstream.call_count == 1, "complete budgeted results may populate the normal cache"
        live_service._CACHE.clear()
        with patch.object(live_service, "_search_libraries") as upstream:
            try:
                live_service.live_search("만료된예산", "title", deadline=time.monotonic() - 1)
            except live_service.LiveSearchDeadlineExceeded:
                pass
            else:
                raise AssertionError("expired budget must stop before starting a fanout")
            assert upstream.call_count == 0 and not live_service._INFLIGHT
        with patch.object(live_service, "_search_libraries", return_value=([result()], failure)) as upstream:
            partial = live_service.live_search("시간예산검증책", "title", deadline=time.monotonic() + 1)
            assert partial["meta"]["partial"] and partial["items"][0]["counts_partial"]
            assert live_service._CACHE.get(live_service._cache_key("시간예산검증책", "title", [], [])) is None
            assert not live_service.live_search("시간예산검증책", "title")["meta"]["cache_hit"]
            assert upstream.call_count == 2, "budget partial must not contaminate later normal searches"
        live_service._CACHE.clear()

        entered, release = threading.Event(), threading.Event()
        def normal_fanout(*args, **kwargs):
            entered.set()
            assert release.wait(2), "test did not release the ordinary search"
            return [result()], success

        with patch.object(live_service, "_search_libraries", side_effect=normal_fanout) as upstream:
            with ThreadPoolExecutor(max_workers=1) as executor:
                leader = executor.submit(live_service.live_search, "일반진행", "title")
                try:
                    assert entered.wait(2)
                    key = live_service._cache_key("일반진행", "title", [], [])
                    ordinary_future = live_service._INFLIGHT[key]
                    try:
                        live_service.live_search("일반진행", "title", deadline=time.monotonic() + 0.02)
                    except live_service.LiveSearchDeadlineExceeded:
                        pass
                    else:
                        raise AssertionError("short follower must stop at its own deadline")
                    assert not leader.done() and not ordinary_future.cancelled()
                    assert live_service._INFLIGHT.get(key) is ordinary_future
                    assert upstream.call_count == 1
                finally:
                    release.set()
                assert not leader.result(timeout=2)["meta"]["partial"]
        assert not live_service._INFLIGHT
        live_service._CACHE.clear()

        entered, release = threading.Event(), threading.Event()
        def independent_fanout(*args, deadline=None, **kwargs):
            if deadline is not None:
                entered.set()
                assert release.wait(2)
                return [result()], failure
            return [result()], success

        with patch.object(live_service, "_search_libraries", side_effect=independent_fanout) as upstream:
            with ThreadPoolExecutor(max_workers=2) as executor:
                budgeted = executor.submit(live_service.live_search, "독립진행", "title", deadline=time.monotonic() + 1)
                try:
                    assert entered.wait(2)
                    ordinary = executor.submit(live_service.live_search, "독립진행", "title")
                    assert not ordinary.result(timeout=1)["meta"]["partial"]
                    assert not budgeted.done() and upstream.call_count == 2
                finally:
                    release.set()
                assert budgeted.result(timeout=2)["meta"]["partial"]
        assert not live_service._INFLIGHT
        assert not live_service.live_search("독립진행", "title")["meta"]["partial"]

    fast_done, release, slow_done = threading.Event(), threading.Event(), threading.Event()
    class Connector:
        def search_library(self, code, cfg, query, field, limit, timeout):
            if code == "mapo":
                fast_done.set()
                return [result()]
            try:
                release.wait(2)
                return []
            finally:
                slow_done.set()

    try:
        with patch.object(live_service, "_CACHE", TTLMemoryCache(600)), \
                patch.object(live_service, "_DETAIL_CACHE", TTLMemoryCache(600)), \
                patch.object(live_service, "_connector_for_library", return_value=Connector()):
            payload = live_service.live_search("시간예산검증책", "title", libraries_raw="mapo,yongsan", deadline=time.monotonic() + 0.1)
            assert fast_done.is_set() and payload["total"] == 1 and payload["meta"]["partial"]
            assert payload["meta"]["successful_libraries"] == 1
            assert live_service._CACHE.get(live_service._cache_key("시간예산검증책", "title", [], ["mapo", "yongsan"])) is None
    finally:
        release.set()
        assert slow_done.wait(2)


def assert_representative_edition_contract():
    """A card holding several editions shows the edition most libraries hold, whichever library answers
    first, and counts the editions for the book page."""
    def record(code, title, publisher, image):
        return {"title": title, "author": "생텍쥐페리", "publisher": publisher, "library_code": code,
                "library_name": code, "platform": "Kyobo_New", "image_url": image}
    records = [
        record("yangcheon", "판묶음검증 (한글판 영문판 세트) : 부제", "산호와진주", "https://example.com/a.jpg"),
        record("mapo", "판묶음검증", "나출판", "https://example.com/b.jpg"),
        record("guro", "판묶음검증", "(주)나출판", "https://example.com/b2.jpg"),
        record("seocho", "판묶음검증", "다출판", "https://example.com/c.jpg"),
    ]
    seen = set()
    for order in (records, list(reversed(records)), records[2:] + records[:2]):
        card = merge_live_results(order)[0]
        seen.add((card["title"], card["publisher"], card["image_url"], card["edition_count"]))
        assert {lib["code"]: lib["edition_publisher"] for lib in card["libraries"]}["yangcheon"] == "산호와진주"
    assert len(seen) == 1, f"representative edition moves with answer order: {seen}"
    title, publisher, image, editions = seen.pop()
    assert (title, publisher, editions) == ("판묶음검증", "나출판", 3) and image.endswith("/b.jpg")


def assert_css_braces_balanced():
    """Every '{' in the style sheets has its '}' (QA 12-18: one lost in a merge put the next rules inside
    the rule above, and the browser dropped them without a word)."""
    for path in sorted((STATIC_DIR / "css").glob("*.css")):
        text = re.sub(r"/\*.*?\*/", "", path.read_text(encoding="utf-8"), flags=re.S)
        text = re.sub(r"\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'", "", text)
        depth = 0
        for line_no, line in enumerate(text.splitlines(), 1):
            for char in line:
                depth += {"{": 1, "}": -1}.get(char, 0)
                assert depth >= 0, f"{path.name}: '}}' with no '{{' near line {line_no}"
        assert depth == 0, f"{path.name}: {depth} '{{' never closed"


def assert_not_held_notice_contract():
    """Famous books no Seoul e-library holds: one note above the results, gone once the original shows."""
    from live_search.not_held import notice_for, match_book
    summary = {"title": "유발 하라리 『사피엔스』: 인류의 거대한 착각", "author": "사유의서재"}
    note = notice_for("사피엔스", "title_author", [summary])
    assert note == {
        "id": "sapiens",
        "text": "『사피엔스』(유발 하라리) 원본 전자책은 서울 공공 전자도서관에 없어요.",
        "below": "아래 결과에는 원본이 없어요.",
        "checked": "12월 18일 기준",
        "author_link": {"label": "유발 하라리의 다른 책 보기", "query": "유발 하라리"},
    }, note
    # Spaces and commas do not count; author or publisher searches get no note.
    for query in ("총균쇠", "총, 균, 쇠", "총 균 쇠", "총,균,쇠"):
        assert (match_book(query, "title") or {}).get("id") == "guns_germs_steel", query
    assert match_book("해리포터", "title_author")["id"] == "harry_potter_1"
    assert match_book("사피엔스", "author") is None and match_book("사피엔스의 미래", "title") is None
    # The original in the results (author matches, title starts with the original): no note.
    assert notice_for("사피엔스", "title", [summary, {"title": "사피엔스 (10주년 기념판)", "author": "유발 하라리 지음, 조현욱 옮김"}]) is None
    assert notice_for("상실의 시대", "title", [{"title": "상실의 시대", "author": "무라카미 하루키"}]) is None
    # Another writer's book of the same name keeps the note.
    assert notice_for("정의란 무엇인가", "title", [{"title": "정의란 무엇인가", "author": "안정수"}])["id"] == "justice"
    # No same-author book in Seoul: no author link; no results: no second line.
    assert "author_link" not in notice_for("듄", "title", [])
    assert notice_for("듄의 메시아", "title", [])["below"] == ""
    assert notice_for("해리포터와 마법사의 돌", "title", [])["below"] == ""
    # One sentence that is always true, whatever the results are (CEO 12-18, after QA).
    for query, title, author in (("상실의 시대", "집중력 상실의 시대", "홋타 슈고"), ("원미동 사람들", "만화 원미동 사람들 1", "양귀자")):
        assert notice_for(query, "title", [{"title": title, "author": author}])["below"] == "아래 결과에는 원본이 없어요."
    analytics = (STATIC_DIR / "js" / "analytics.js").read_text(encoding="utf-8")
    assert '"not_held_notice_view", "not_held_author_click"' in analytics


def assert_author_variant_contract():
    """One writer spelled two ways joins one card on the same title; different people never do."""
    def record(code, title, author, publisher="가출판"):
        return {"title": title, "author": author, "publisher": publisher, "library_code": code,
                "library_name": code, "platform": "Kyobo_New"}

    def cards(records):
        return {(card["title"], card["author"]): sorted(lib["code"] for lib in card["libraries"])
                for card in merge_live_results(records)}

    joined = merge_live_results([
        record("a", "저자묶음검증", "앙투안 드 생텍쥐페리 (지은이)", "더모던"),
        record("b", "저자묶음검증", "앙투안 드 생텍쥐페리 지음", "더모던"),
        record("c", "저자묶음검증", "생텍쥐페리", "더모던"),
        record("d", "저자묶음검증", "앙투안 마리 드 생텍쥐페리"),
        record("e", "저자묶음검증", "앙투안 드 생텍쥐페리 엮음"),
    ])
    assert len(joined) == 1, joined
    assert joined[0]["counts"]["total"] == 5 and joined[0]["author"] == "앙투안 드 생텍쥐페리", joined[0]
    # '외 N개 판': N + 1 publishers are in the library list (더모던, 가출판).
    assert joined[0]["edition_count"] == len({lib["edition_publisher"] for lib in joined[0]["libraries"]}) == 2
    assert {"meta:저자묶음검증|생텍쥐페리", "meta:저자묶음검증|앙투안마리드생텍쥐페리"} <= set(joined[0]["group_aliases"])
    # The card shows the lead edition's own spelling.
    short_lead = merge_live_results([record("a", "저자묶음검증", "생텍쥐페리", "나출판"),
                                     record("b", "저자묶음검증", "생텍쥐페리", "나출판"),
                                     record("c", "저자묶음검증", "앙투안 드 생텍쥐페리", "다출판")])
    assert len(short_lead) == 1 and short_lead[0]["author"] == "생텍쥐페리" and short_lead[0]["publisher"] == "나출판"
    # A role word with or without a space is the same writer.
    assert len(cards([record("a", "저자묶음검증", "수선재 엮음"), record("b", "저자묶음검증", "수선재엮음")])) == 1
    # An adaptation credited to the original writer ('원작') is another book.
    assert len(cards([record("a", "저자묶음검증", "앙투안 드 생텍쥐페리"), record("b", "저자묶음검증", "앙투안 드 생텍쥐페리 원작")])) == 2
    # A team or a house is not a person: '편집부' never joins '다락원 편집부', nor two houses' teams.
    assert len(cards([record(code, "저자묶음검증", "다락원 편집부") for code in "abc"] + [record("d", "저자묶음검증", "편집부", "북토피아")])) == 2
    assert len(cards([record("a", "저자묶음검증", "다락원 편집부"), record("b", "저자묶음검증", "다락원 출판 편집부")])) == 2
    assert len(cards([record("a", "저자묶음검증", "한국 문학 연구회"), record("b", "저자묶음검증", "한국 고전 문학 연구회")])) == 2
    # A team at two houses is two writers; at one house ('(주)다락원' / '다락원') one.
    assert len(merge_live_results([record("a", "저자묶음검증", "편집부", "다락원"), record("b", "저자묶음검증", "편집부", "북토피아")])) == 2
    assert len(merge_live_results([record("a", "저자묶음검증", "편집부", "다락원"), record("b", "저자묶음검증", "편집부 엮음", "(주)다락원")])) == 1
    # A team naming its house stays one card however the publisher is spelled.
    assert len(merge_live_results([record("a", "저자묶음검증", "미디어Q 편집부", "미디어Q"), record("b", "저자묶음검증", "미디어Q 편집부", "미디어큐")])) == 1
    # A person stays one card across houses, '외' included.
    assert len(cards([record("a", "저자묶음검증", "최재천 외 6명", "가출판"), record("b", "저자묶음검증", "최재천", "나출판")])) == 1
    # The screen shows the author as the lead edition writes it; role words only help comparing.
    shown = merge_live_results([record(code, "저자묶음검증", "꽃마리쌤 엮음") for code in "ab"] + [record("c", "저자묶음검증", "꽃마리쌤")])
    assert len(shown) == 1 and shown[0]["author"] == "꽃마리쌤 엮음", shown
    # Same surname, other person: never one card.
    assert len(cards([record("a", "저자묶음검증", "김영하"), record("b", "저자묶음검증", "김영수")])) == 2
    assert len(cards([record("a", "저자묶음검증", "김 영하"), record("b", "저자묶음검증", "김영하 지음")])) == 1
    assert len(cards([record("a", "저자묶음검증", "어니스트 헤밍웨이"), record("b", "저자묶음검증", "제임스 헤밍웨이")])) == 2
    # Other title: never joined.
    assert len(cards([record("a", "저자묶음검증", "앙투안 드 생텍쥐페리"), record("b", "저자묶음검증2", "생텍쥐페리")])) == 2
    # A bare last name with two possible owners of near size stays apart; with one clear owner it joins.
    split = cards([record("a", "저자묶음검증", "어니스트 헤밍웨이"), record("b", "저자묶음검증", "제임스 헤밍웨이"),
                   record("c", "저자묶음검증", "헤밍웨이")])
    assert len(split) == 3, split
    clear = cards([record(code, "저자묶음검증", "어니스트 헤밍웨이") for code in "abcd"]
                  + [record("e", "저자묶음검증", "제임스 헤밍웨이"), record("f", "저자묶음검증", "헤밍웨이")])
    assert clear[("저자묶음검증", "어니스트 헤밍웨이")] == list("abcdf") and len(clear) == 2, clear
    # An initial ('E. 헤밍웨이') is not enough to know the writer.
    assert len(cards([record("a", "저자묶음검증", "어니스트 헤밍웨이"), record("b", "저자묶음검증", "E. 헤밍웨이")])) == 2


def assert_detail_same_card_contract():
    """A book page opened from its address counts the card search shows (title | author), found through
    the bare title too, and never another card of the same work by a longer author name."""
    target = {"title": "같은카드검증 (한글판 영문판 세트) : 긴 부제", "author": "생텍", "publisher": "가출판"}
    long_only = {**target, "group_key": "meta:같은카드검증|생텍", "counts": {"total": 1}, "libraries": [{"code": "yangcheon"}]}
    card = {"title": "같은카드검증", "author": "생텍", "publisher": "나출판", "group_key": "meta:같은카드검증|생텍",
            "counts": {"total": 13}, "libraries": [{"code": "mapo"}]}
    other = {"title": "같은카드검증", "author": "앙투안 생텍", "publisher": "다출판",
             "group_key": "meta:같은카드검증|앙투안생텍", "counts": {"total": 23}, "libraries": [{"code": "guro"}]}
    calls = {}

    def fake_search(*, query, refine="", **kwargs):
        calls[query] = refine
        if query == "같은카드검증":
            return {"items": [other, card], "meta": {}}
        return {"items": [long_only], "meta": {}}

    with patch.object(live_search_routes, "live_search", side_effect=fake_search):
        selected = live_search_routes._find_complete_live_book(target)
    assert calls.get("같은카드검증") == "생텍", "bare title query is narrowed to the card's author"
    assert selected["counts"]["total"] == 13 and selected["publisher"] == "나출판", "book page counts the search card"


def assert_detail_deadline_contract():
    target = {"title": "시간예산검증책 : 부제", "author": "올바른 작가", "publisher": "출판사"}
    book = {**target, "counts": {"total": 1}, "libraries": [{"code": "mapo"}]}
    family = {**book, "title": "시간예산검증책", "counts": {"total": 4}, "counts_partial": True}
    empty = {**book, "counts": {"total": 0}, "libraries": []}
    wrong = {**book, "author": "다른 작가", "counts": {"total": 99}}
    clock, calls = [100.0], []
    queries = [target["title"], "시간예산검증책", "시간예산검증책 추가"]

    def fake_search(*, query, deadline, **kwargs):
        calls.append((query, deadline))
        if query == queries[-1]:
            raise live_service.LiveSearchDeadlineExceeded("test deadline")
        return {"items": [book, wrong], "meta": {}}

    with patch.object(live_search_routes, "LIVE_DETAIL_TOTAL_TIMEOUT", 5), \
            patch.object(live_search_routes.time, "monotonic", side_effect=lambda: clock[0]), \
            patch.object(live_search_routes, "_title_search_candidates", return_value=queries), \
            patch.object(live_search_routes, "live_search", side_effect=fake_search):
        selected = live_search_routes._find_complete_live_book(target)
    assert sorted(call[0] for call in calls) == sorted(queries), "every title candidate runs at once"
    assert [call[1] for call in calls] == [105.0] * 3, "title candidates share one detail budget"
    assert selected["author"] == target["author"] and not selected["_live_detail_complete"]
    with patch.object(live_search_routes, "live_search", side_effect=live_service.LiveSearchDeadlineExceeded("test deadline")):
        unknown_author = live_search_routes._find_complete_live_book({**target, "author": ""}, book)
    assert unknown_author["author"] == book["author"] and not unknown_author["_live_detail_complete"]

    client = app.test_client()
    for endpoint in ("live_book_detail", "live_book_summary"):
        route = f"/api/{endpoint}?title={quote(target['title'])}&author={quote(target['author'])}"
        for fallback, expected_status in [(book, 200), (family, 200), (empty, 502), (wrong, 502), (None, 502)]:
            clock[0] = 100
            with patch.object(live_search_routes, "LIVE_DETAIL_TOTAL_TIMEOUT", 1), \
                    patch.object(live_search_routes.time, "monotonic", side_effect=lambda: clock[0]), \
                    patch.object(live_search_routes, "get_cached_live_detail", return_value=copy.deepcopy(fallback)), \
                    patch.object(live_search_routes, "live_search", side_effect=live_service.LiveSearchDeadlineExceeded("test deadline")), \
                    patch("builtins.print"):
                response = client.get(route)
            assert response.status_code == expected_status, f"{endpoint}: invalid fallback accepted: {response.status_code}"
            if expected_status == 200:
                payload = response.get_json()
                assert payload["counts_partial"]
                assert payload.get("book", payload)["author"] == target["author"]
                assert payload.get("book", payload)["counts"]["total"] == fallback["counts"]["total"]
        with patch.object(live_search_routes, "get_cached_live_detail", return_value=None), \
                patch.object(live_search_routes, "live_search", return_value={"items": [], "meta": {}}):
            assert client.get(route).status_code == 404, "complete empty detail is distinct from timed-out lookup"
        for meta in ({"partial": True}, {"diagnostics": [{"error_count": 1}]}):
            with patch.object(live_search_routes, "get_cached_live_detail", return_value=None), \
                    patch.object(live_search_routes, "live_search", return_value={"items": [], "meta": meta}), \
                    patch("builtins.print"):
                assert client.get(route).status_code == 502, "failed empty lookup must not become a completed 404"


def assert_status_budget_cache_contract():
    assert isinstance(status_api_routes.STATUS_CACHE, TTLMemoryCache)
    assert status_api_routes.STATUS_CACHE.max_items == status_api_routes.STATUS_CACHE_SIZE
    clock = {"mono": 100.0, "wall": 100.0}
    cache = TTLMemoryCache(2, max_items=2)
    calls = []
    class Response:
        text = "mock status"
        def raise_for_status(self):
            pass

    class Session:
        duration = 0.0
        def get(self, url, params=None, timeout=None, **kwargs):
            calls.append({"url": url, "params": dict(params or {}), "timeout": timeout})
            clock["mono"] += min(self.duration, timeout)
            return Response()

    session = Session()
    client = app.test_client()
    route = "/api/dobong_status?brcd=smoke-budget&category_id=test-category&debug=1"
    key = "dobong:smoke-budget:001,002:test-category"
    with patch.object(status_api_routes, "STATUS_CACHE", cache), \
            patch.object(status_api_routes, "DOBONG_STATUS_TOTAL_TIMEOUT", 12), \
            patch.object(status_api_routes, "DOBONG_STATUS_ATTEMPT_TIMEOUT", 4.5), \
            patch.object(status_api_routes.time, "monotonic", side_effect=lambda: clock["mono"]), \
            patch.object(live_cache.time, "time", side_effect=lambda: clock["wall"]), \
            patch.object(status_api_routes, "get_status_session", return_value=session):
        session.duration = 4.5
        with patch.object(status_api_routes, "parse_dobong_status", return_value=None):
            response = client.get(route)
            assert response.status_code == 502 and response.get_json()["status"] is None
            assert [call["timeout"] for call in calls] == [4.5, 4.5, 3.0]
            assert len(response.get_json()["attempted"]) == 3
            assert cache.get(key) is None, "failed status must not be cached"
            clock["mono"] = 100
            assert client.get(route).status_code == 502
            assert len(calls) == 6, "a failed status must be retried rather than reused"

        calls.clear()
        clock["mono"] = 100
        session.duration = 0.1
        status = {"owned": 2, "loaned": 1, "available": 1, "reserved": 0}
        with patch.object(status_api_routes, "parse_dobong_status", side_effect=[None] * 5 + [status]) as parser:
            response = client.get(route)
            assert response.status_code == 200 and response.get_json()["product_cd"] == "002"
            paths = [call["url"].rsplit("/", 1)[-1] for call in calls]
            assert paths == ["Ebook_Detail.asp", "ebook_View.asp", "audio_View.asp", "Ebook_Detail.asp", "audio_View.asp", "ebook_View.asp"]
            assert [call["params"]["product_cd"] for call in calls] == ["001"] * 3 + ["002"] * 3
            assert all(call["params"].get("category_id") == "test-category" for call in calls if "View.asp" in call["url"])
            parser.side_effect = None
            parser.return_value = status
            assert client.get(route).get_json() == response.get_json() and len(calls) == 6
            cached = cache.get(key)
            assert cached["status"]["owned"] == 2 and "payload" not in cached
            cached["status"]["owned"] = 99
            assert cache.get(key)["status"]["owned"] == 2
            clock["wall"] += 3
            assert client.get(route).status_code == 200 and len(calls) == 7
            cache.clear()
            assert cache.get(key) is None
            assert client.get(route).status_code == 200 and len(calls) == 8
            # A good answer is kept by the CDN for a minute; a failure never is.
            assert client.get(route).headers.get("Cache-Control") == status_api_routes.STATUS_CDN_CACHE
        with patch.object(status_api_routes, "parse_dobong_status", return_value=None):
            cache.clear()
            clock["mono"] = 200
            failed = client.get(route)
            assert failed.status_code == 502 and "s-maxage" not in (failed.headers.get("Cache-Control") or "")


        cache.clear()
        value = {"status": {"owned": 2}}
        cache.set("a", value)
        value["status"]["owned"] = 99
        cache.set("b", {"status": {"owned": 3}})
        assert cache.get("a")["status"]["owned"] == 2
        cache.set("c", {"status": {"owned": 4}})
        assert len(cache._items) == 2 and cache.get("a") is None
        clock["wall"] += 3
        assert cache.get("b") is None and cache.get("c") is None
        assert not cache._items


def assert_seo_public_projection_contract():
    """Synthetic Search Console input must remain private in every public output."""
    kinds = ("indexing", "index_monitor", "technical", "ctr", "ranking", "query_theme",
             "target_page", "target_keyword", "query_mapping", "search_ux")
    query = 'QA_PRIVATE_QUERY_7F3A 검증비공개검색어 "quoted" 전자도서관'
    private_page = f"https://example.invalid/QA_PRIVATE_PAGE_7F3A?q={quote(query)}"
    extra = "QA_EXTRA_SECRET_7F3A"
    metrics = {"impressions": 9876543, "clicks": 7654321, "ctr": 0.00123456789,
               "position": 8.7654321, "delta_impressions": 3456789}
    evidence = {**metrics, "query": query, "page": private_page, "sample_queries": [query],
                "private_extra": extra, "traffic_bucket": extra, "coverage_state": extra,
                "verdict": extra, "error": extra, "status_code": 503,
                "broken_images": [private_page], "broken_internal_links": [private_page]}
    opportunities = []
    for kind in kinds:
        item = seo_planner.make_opportunity(kind, f'{query} {private_page}', extra, copy.deepcopy(evidence), extra)
        item.update({"private_extra": extra, "unknown_nested": {"account_id": extra}, "automation_level": extra})
        item["required_roles"].append(extra)
        item["required_checks"].append(extra)
        item["guardrails"].append(extra)
        opportunities.append(item)
    plan = {"schema_version": "seo_opportunity_plan.v1", "generated_date": "2026-10-14",
            "source_audit_generated_at": extra, "site_url": f"sc-domain:{extra}", "base_url": private_page,
            "period_days": 28, "dry_run_source": True, "guardrails": [extra], "opportunities": opportunities,
            "unknown_header": extra, "visitor_count": 9876543, "raw_property_id": extra}
    original = copy.deepcopy(plan)
    public = seo_planner.sanitize_plan(plan)
    public_markdown = seo_planner.render_markdown(plan, public=True)
    header_keys = {"schema_version", "generated_date", "source_audit_generated_at", "site_url", "base_url",
                   "period_days", "dry_run_source", "guardrails", "opportunities"}
    item_keys = {"id", "type", "priority", "title", "rationale", "suggested_action", "automation_level",
                 "required_roles", "required_checks", "guardrails", "evidence_summary"}
    assert set(public) == header_keys
    assert public["schema_version"] == "seo_opportunity_plan.v1" and public["dry_run_source"] is True
    assert public["period_days"] == 28 and public["generated_date"] == "2026-10-14"
    assert public["site_url"] == public["base_url"] == "https://www.soulib.kr"
    assert len(public["opportunities"]) == len(kinds)
    for index, item in enumerate(public["opportunities"], 1):
        assert set(item) == item_keys
        assert item["type"] == kinds[index - 1] and item["id"] == f"{item['type']}-{index}"
        assert item["required_roles"] == list(seo_planner.ROLE_MAP[item["type"]])
        assert item["required_checks"] == list(seo_planner.CHECK_MAP[item["type"]])
        assert item["automation_level"] == seo_planner.AUTOMATION_LEVEL[item["type"]]
        assert item["title"] in public_markdown and all(role in public_markdown for role in item["required_roles"])
        assert all(check in public_markdown for check in item["required_checks"])
    assert plan == original, "public projection must not mutate private evidence"
    private_json = json.dumps(plan, ensure_ascii=False)
    private_markdown = seo_planner.render_markdown(plan, public=False)
    assert json.loads(private_json)["opportunities"][0]["evidence"]["query"] == query
    assert query in private_markdown and private_page in private_markdown
    assert str(metrics["impressions"]) in private_json and str(metrics["impressions"]) in private_markdown

    def assert_redacted(public_json, markdown):
        encoded = json.dumps(public_json, ensure_ascii=False)
        forbidden = ["qa_private_query_7f3a", "검증비공개검색어", "qa_private_page_7f3a",
                     extra.lower(), quote("검증비공개검색어").lower(), quote(query).lower(),
                     "9876543", "7654321", "8.7654321", "3456789",
                     "노출: 500회 이상", "클릭 있음", "클릭 없음", "순위: 1페이지권", "순위: 개선 여지 있음"]
        for value in forbidden:
            assert value not in encoded.lower() and value not in markdown.lower(), "private SEO data leaked"
        for item in public_json["opportunities"]:
            assert "evidence" not in item and "private_extra" not in item and "unknown_nested" not in item
            assert "impressions" not in item and "clicks" not in item and "position" not in item
    assert_redacted(public, public_markdown)
    malformed = copy.deepcopy(plan)
    malformed.update({"schema_version": extra, "generated_date": extra, "period_days": extra})
    malformed["opportunities"][0].update({"type": extra, "priority": extra})
    closed = seo_planner.sanitize_plan(malformed)
    assert closed["opportunities"][0]["type"] == "review" and closed["opportunities"][0]["priority"] == "P3"
    assert_redacted(closed, seo_planner.render_markdown(malformed, public=True))

    # Real argparse/build/write wiring with a synthetic audit and local temp files.
    row = {**metrics, "query": query, "page": private_page, "private_extra": extra}
    search_row = {**row, "page": f"https://example.invalid/search?q={quote(query)}"}
    audit = {"generated_at": "2026-10-14T00:00:00Z", "site_url": f"sc-domain:{extra}",
             "base_url": private_page, "dry_run": True,
             "url_inspection": {"inspected": [{"url": private_page, "verdict": "FAIL", "unindexed_days": 15},
                                               {"url": private_page, "error": extra}]},
             "technical_checks": {"pages": [{"url": private_page, "ok": False, "status_code": 503}]},
             "search_console": {"periods": [{"days": 28, "top_queries": [row], "top_pages": [row],
                                               "top_page_queries": [search_row]}],
                                "targets": {"pages": [{"page": private_page, "periods": {"28": metrics}}],
                                            "keywords": [{"query": query, "periods": {"28": metrics}}]}}}
    with TemporaryDirectory(prefix="soulib-seo-smoke-") as directory:
        directory = Path(directory)
        audit_path, private_path, public_path, issue_path = [directory / name for name in ("audit.json", "private.json", "public.json", "issue.md")]
        audit_path.write_text(json.dumps(audit, ensure_ascii=False), encoding="utf-8")
        result = subprocess.run([sys.executable, str(ROOT_DIR / "scripts/seo_opportunity_planner.py"), str(audit_path),
                                 "--max-opportunities", "50", "--json-output", str(private_path),
                                 "--public-json-output", str(public_path), "--github-issue-md", str(issue_path),
                                 "--public-summary", "--markdown"], capture_output=True, text=True, check=True)
        public_cli = json.loads(public_path.read_text(encoding="utf-8"))
        private_cli = json.loads(private_path.read_text(encoding="utf-8"))
        issue = issue_path.read_text(encoding="utf-8")
        assert {item["type"] for item in public_cli["opportunities"]} == set(kinds)
        assert public_cli["dry_run_source"] is True and public_cli["schema_version"] == "seo_opportunity_plan.v1"
        assert result.stdout == issue == seo_planner.render_markdown(private_cli, public=True)
        assert_redacted(public_cli, issue)
        private_text = json.dumps(private_cli, ensure_ascii=False)
        assert any(item["evidence"].get("query") == query for item in private_cli["opportunities"])
        assert private_page in private_text and "9876543" in private_text and extra in private_text
        assert "9876543" in seo_planner.render_markdown(private_cli, public=False)
        common = [sys.executable, str(ROOT_DIR / "scripts/seo_opportunity_planner.py"), str(audit_path), "--max-opportunities", "50"]
        public_stdout = subprocess.run(common + ["--public-summary"], capture_output=True, text=True, check=True)
        stdout_plan = json.loads(public_stdout.stdout)
        assert stdout_plan == public_cli, "public-summary stdout JSON must use the same safe projection"
        assert_redacted(stdout_plan, issue)
        private_stdout = subprocess.run(common, capture_output=True, text=True, check=True)
        assert json.loads(private_stdout.stdout) == private_cli, "default stdout must preserve the private plan"


def assert_partial_provenance_contract():
    title = "검증책"
    result = LiveSearchResult(title=title, author="작가", library_code="mapo", library_name="마포", library_short="마포", platform="Kyobo_New")
    success = [{"errors": [], "error_count": 0, "failed_libraries": [], "searched_libraries": 1, "successful_libraries": 1}]
    cases = [(title, "", "", []), ("검증", "", "", ["query_scope"]),
             (title, "교보", "", ["scope_limited"]), ("검증", "교보", "", ["scope_limited", "query_scope"])]
    for query, providers, libraries, expected in cases:
        with patch.object(live_service, "_CACHE", TTLMemoryCache(600)), \
                patch.object(live_service, "_DETAIL_CACHE", TTLMemoryCache(600)), \
                patch.object(live_service, "_search_libraries", return_value=([result], success)):
            payload = live_service.live_search(query, "title", providers_raw=providers, libraries_raw=libraries)
            item = live_search_routes._attach_summary_urls(payload, query)["items"][0]
            assert item["counts_partial_reasons"] == expected and item["failed_libraries"] == []
            assert not payload["meta"]["partial"] and "upstream_failure" not in item["counts_partial_reasons"]
    placeholder = live_search_routes._placeholder_live_book({"title": title})
    assert placeholder["counts_partial"] and placeholder["counts_partial_reasons"] == [] and placeholder["failed_libraries"] == []
    unknown = live_service.counts_partial_provenance(title, {"title": title, "counts_partial": True})
    assert unknown == {"counts_partial": True, "counts_partial_reasons": [], "failed_libraries": []}
    legacy_errors = {"partial": True, "failed_libraries": [], "diagnostics": [{"error_count": 2, "errors": [{"library_code": "mapo"}, {"library_code": "seongbuk"}]}]}
    provenance = live_service.counts_partial_provenance(title, {"title": title}, legacy_errors)
    assert provenance["counts_partial_reasons"] == ["upstream_failure"] and provenance["failed_libraries"] == ["mapo", "seongbuk"]

    class Connector:
        def search_library(self, code, cfg, query, field, limit, timeout):
            if code == "seongbuk":
                raise RuntimeError("synthetic upstream failure")
            return [result]
    for codes, total in [("mapo,seongbuk", 1), ("seongbuk", 0)]:
        with patch.object(live_service, "_CACHE", TTLMemoryCache(600)), \
                patch.object(live_service, "_DETAIL_CACHE", TTLMemoryCache(600)), \
                patch.object(live_service, "_connector_for_library", return_value=Connector()):
            payload = live_service.live_search(title, "title", libraries_raw=codes)
        assert payload["total"] == total and payload["meta"]["partial"]
        assert payload["meta"]["failed_libraries"] == ["seongbuk"]
        if total:
            assert payload["items"][0]["counts_partial_reasons"] == ["upstream_failure", "scope_limited"]

    target = {"title": "검증책 : 부제", "author": "올바른 작가"}
    item = {**target, "counts": {"total": 1}, "libraries": [{"code": "mapo"}]}
    richer = {**item, "title": title, "counts": {"total": 4}}
    def search(*, query, **kwargs):
        return {"items": [item], "meta": legacy_errors} if query == target["title"] else {"items": [richer], "meta": {}}
    with patch.object(live_search_routes, "live_search", side_effect=search):
        selected = live_search_routes._find_complete_live_book(target)
    assert selected["counts"]["total"] == 4 and selected["_live_detail_complete"]
    assert selected["counts_partial_reasons"] == [] and selected["failed_libraries"] == []
    fallback = {**item, "counts": {"total": 9}, "counts_partial": True,
                "counts_partial_reasons": ["upstream_failure"], "failed_libraries": ["yongsan"]}
    with patch.object(live_search_routes, "live_search", return_value={"items": [item], "meta": legacy_errors}):
        selected = live_search_routes._find_complete_live_book(target, fallback)
    assert selected["counts_partial_reasons"] == ["upstream_failure"] and selected["failed_libraries"] == ["yongsan"]
    for endpoint in ("live_book_summary", "live_book_detail"):
        with patch.object(live_search_routes, "get_cached_live_detail", return_value=copy.deepcopy(fallback)), \
                patch.object(live_search_routes, "live_search", side_effect=live_service.LiveSearchDeadlineExceeded("deadline")):
            response = app.test_client().get(f"/api/{endpoint}?title={quote(target['title'])}&author={quote(target['author'])}")
        assert response.status_code == 200
        payload = response.get_json()
        assert payload["counts_partial_reasons"] == ["upstream_failure", "deadline"]
        assert payload["failed_libraries"] == ["yongsan"]
        if endpoint == "live_book_detail":
            assert payload["book"]["counts_partial_reasons"] == payload["counts_partial_reasons"]
            assert payload["book"]["failed_libraries"] == payload["failed_libraries"]
    config = live_service.LIBRARIES["dobong"]
    assert config["platform"] == "Kyobo_New" and "/elibrary-front/" in config["homepage_url"]
    assert "dobong" not in live_service.SPECIAL_CONNECTOR_FACTORIES
    modern = {"code": "dobong", "platform_code": "Kyobo_New", "brcd": "QA", "ctts_dvsn_code": "001", "ctgr_id": "001"}
    assert live_search_routes._status_kind(modern) == "kyobo" and live_search_routes._status_supported(modern)
    legacy = {"code": "dobong", "platform_code": "Kyobo", "brcd": "QA"}
    assert live_search_routes._status_kind(legacy) == "dobong" and live_search_routes._status_supported(legacy)


def assert_book_holdings_contract(client):
    """Growth test candidate 1: recorded holdings on the first screen of half the book pages."""
    from datetime import date, timedelta

    # The weekly catalog job keeps holdings fresh; a stalled job shows up here.
    catalog_books = seo_books._load_catalog()[0]
    today = app_search._holdings_today()
    stale = 0
    for entry in catalog_books:
        try:
            checked = date.fromisoformat(str(entry.get("checked_at") or "")[:10])
        except ValueError:
            stale += 1
            continue
        if (today - checked).days > app_search.HOLDINGS_MAX_AGE_DAYS:
            stale += 1
    if catalog_books and stale > len(catalog_books) * 0.10:
        raise AssertionError(f"{stale}/{len(catalog_books)} catalog books were checked over 45 days ago; is seo-book-catalog.yml running?")

    holders = app_search._holdings_holders
    for districts, city_wide, text in ((15, [], "서울 15개 구 전자도서관"),
                                       (15, ["서울도서관"], "서울 15개 구와 서울도서관"),
                                       (22, ["서울도서관", "서울시교육청"], "서울 22개 구와 서울도서관·서울시교육청"),
                                       (0, ["서울도서관"], "서울도서관")):
        if holders(districts, city_wide) != text:
            raise AssertionError(f"holdings wording: {holders(districts, city_wide)!r} != {text!r}")
    groups = {app_search.book_holdings_group(slug) for slug in ("a", "b", "c", "d", "e", "f", "g", "h")}
    if groups != {"A", "B"} or app_search.book_holdings_group("x") != app_search.book_holdings_group("x"):
        raise AssertionError("holdings test groups must split pages and stay fixed per address")

    libraries = [
        {"code": "gangnam", "short": "강남", "service_type": "Owned", "provider": "교보전자책"},
        {"code": "gangnam", "short": "강남", "service_type": "Owned", "provider": "웅진북센"},
        {"code": "gangnam", "short": "강남", "service_type": "Owned", "provider": "인터파크"},
        {"code": "gangdong_owned", "short": "강동", "service_type": "Owned", "provider": "YES24"},
        {"code": "seodaemun_owned", "short": "서대문", "service_type": "Owned", "provider": "교보문고"},
        {"code": "seodaemun_subs", "short": "서대문", "service_type": "Subscription", "provider": "교보문고"},
        {"code": "jongno", "short": "종로", "service_type": "Owned", "provider": "YES24"},
        {"code": "junggu", "short": "중구", "service_type": "Owned", "provider": "교보문고"},
        {"code": "mapo", "short": "마포", "service_type": "Owned", "provider": "교보문고"},
        {"code": "seoul", "short": "서울도서관", "service_type": "Subscription", "provider": "교보문고"},
        {"code": "sen_subs", "short": "교육청", "service_type": "Subscription", "provider": "서울시교육청"},
    ]
    titles = [f"스모크 소장 블록 {n}" for n in range(1, 9)]
    catalog_tmp = ROOT_DIR / "web" / "data" / "_tmp_smoke_holdings_catalog.json"
    catalog_tmp.write_text(json.dumps({
        "version": 1, "generated_at": "2026-12-03",
        "books": [{"title": title, "author": "테스터", "publisher": "테스트", "image_url": "", "library_count": 7,
                   "libraries": libraries, "checked_at": "2026-12-03"} for title in titles],
    }, ensure_ascii=False), encoding="utf-8")
    previous_catalog = os.environ.get("SEO_BOOKS_CATALOG_PATH")
    os.environ["SEO_BOOKS_CATALOG_PATH"] = str(catalog_tmp)
    try:
        books = {book["title"]: book for book in seo_books.get_seo_books() if book["title"] in titles}
        by_group = {}
        for title in titles:
            by_group.setdefault(app_search.book_holdings_group(books[title]["slug"]), books[title])
        if set(by_group) != {"A", "B"}:
            raise AssertionError("holdings smoke catalog needs one book in each group")
        a_path = "/books/" + quote(by_group["A"]["slug"])
        b_path = "/books/" + quote(by_group["B"]["slug"])
        with patch.object(app_search, "_holdings_today", return_value=date(2026, 12, 15)):
            a_page = assert_response(client, a_path).get_data(as_text=True)
            b_page = assert_response(client, b_path).get_data(as_text=True)
        holdings_block = a_page.split("data-book-holdings", 1)[-1].split("</div>", 1)[0]
        # Districts counted as '구' (서대문 owned + subscription is one), city-wide libraries named.
        if app_search._snapshot_view(by_group["A"])["count"] == 6:
            raise AssertionError("smoke catalog should hold one district twice to test district counting")
        expected = [
            "서울 6개 구와 서울도서관·서울시교육청 소장", "· 12월 3일 확인",
            "종로 YES24", "중구 교보문고", "서대문 교보문고·구독형", "마포 교보문고",
            "강남 교보문고·웅진북센", "강동 YES24", "서울도서관 구독형", "서울시교육청 구독형",
        ]
        for marker in expected:
            if marker not in holdings_block:
                raise AssertionError(f"A-group book page first screen is missing {marker!r}")
        if "인터파크" in holdings_block or 'href=' in holdings_block:
            raise AssertionError("holdings names are plain text with at most two apps per place")
        if holdings_block.index("종로") > holdings_block.index("강남"):
            raise AssertionError("holdings follow the library guide order")
        if a_page.index("data-book-holdings") > a_page.index("도서관 찾는 중"):
            raise AssertionError("holdings block must sit above the loading line")
        title_a = by_group["A"]["title"]
        new_description = (f'<meta name="description" content="{title_a} 전자책은 서울 6개 구와 서울도서관·서울시교육청에 있습니다. '
                           f"종로, 중구, 서대문, 마포, 강남 외 1개 구와 서울도서관·서울시교육청(12월 3일 확인). 도서관마다 지금 대출 가능한지 볼 수 있습니다.")
        if new_description not in a_page:
            raise AssertionError("A-group book page without a story should use the holdings description")
        if "book-holdings-head" in b_page or "lib-placeholder-card" not in b_page:
            raise AssertionError("B-group book page must stay as it was")
        if f'content="{by_group["B"]["summary"]}"' not in b_page:
            raise AssertionError("B-group book page keeps the old description")
        with patch.object(app_search, "_holdings_today", return_value=date(2026, 12, 3) + timedelta(days=46)):
            stale_page = assert_response(client, a_path).get_data(as_text=True)
        if "book-holdings-head" in stale_page or f'content="{by_group["A"]["summary"]}"' not in stale_page:
            raise AssertionError("holdings older than 45 days must hide the block and restore the old description")
        with patch.object(app_search, "_holdings_today", return_value=date(2026, 12, 3) + timedelta(days=45)):
            edge_page = assert_response(client, a_path).get_data(as_text=True)
        if "book-holdings-head" not in edge_page:
            raise AssertionError("holdings checked exactly 45 days ago still show")
        story_path = ROOT_DIR / "content" / "books" / f"{by_group['A']['slug']}.md"
        story_path.write_text("---\ntitle: 소장 블록 소개\nupdated: 2026-12-03\n---\n\n소개 글 첫 문장이다.\n", encoding="utf-8")
        try:
            with patch.object(app_search, "_holdings_today", return_value=date(2026, 12, 15)):
                story_page = assert_response(client, a_path).get_data(as_text=True)
        finally:
            story_path.unlink(missing_ok=True)
        if "book-holdings-head" not in story_page or '<meta name="description" content="소개 글 첫 문장이다.' not in story_page:
            raise AssertionError("A-group page with a story shows the block and keeps the story description")
        detail = assert_response(client, "/live_book?title=" + quote(title_a) + "&author=" + quote("테스터")).get_data(as_text=True)
        if "book-holdings-head" in detail:
            raise AssertionError("search detail page must not show the holdings block")
    finally:
        catalog_tmp.unlink(missing_ok=True)
        if previous_catalog is None:
            os.environ.pop("SEO_BOOKS_CATALOG_PATH", None)
        else:
            os.environ["SEO_BOOKS_CATALOG_PATH"] = previous_catalog

def assert_usage_limits_contract(client):
    """Static files come from public/ (served by the CDN on Vercel) at the same /static address;
    crawlers stay off the API and the search detail page."""
    response = client.get("/static/css/search.css")
    assert response.status_code == 200 and response.data == (STATIC_DIR / "css" / "search.css").read_bytes()
    assert not (WEB_DIR / "static").exists(), "static files belong in public/static"
    robots = client.get("/robots.txt").get_data(as_text=True)
    assert "Disallow: /api/" in robots and "Disallow: /live_book" in robots and "Sitemap:" in robots
    assert client.get("/favicon.ico").status_code == 200
    # Served by the app itself (Cloud Run has no CDN in front): versioned files are kept a year,
    # images a day, other files five minutes; pages are never kept.
    assert client.get("/static/css/search.css?v=1").headers["Cache-Control"] == "public, max-age=31536000, immutable"
    assert client.get("/static/img/app-icon-600.png").headers["Cache-Control"] == "public, max-age=86400"
    assert client.get("/static/robots.txt").headers["Cache-Control"] == "public, max-age=300"
    assert "no-store" in client.get("/").headers["Cache-Control"]
    # Firebase Hosting in front of Cloud Run: it serves public/ (only /static) itself and sends
    # every other address to the Seoul service; it must never cache or rewrite pages on its own.
    hosting = json.loads((ROOT_DIR / "firebase.json").read_text(encoding="utf-8"))["hosting"]
    assert hosting["public"] == "public" and sorted(p.name for p in (ROOT_DIR / "public").iterdir()) == ["static"]
    assert hosting["rewrites"] == [{"source": "**", "run": {"serviceId": "soulib", "region": "asia-northeast3"}}]
    assert all(rule["source"].startswith("/static/") for rule in hosting["headers"])



def assert_seoul_connect_retry_contract():
    """Seoul Library: a connection not accepted in time is tried once more, quickly; nothing else is."""
    import requests
    from utils import http as http_utils

    class FakeSession:
        def __init__(self, failures, error=requests.exceptions.ConnectTimeout):
            self.failures, self.error, self.timeouts = failures, error, []

        def get(self, url, timeout=None, **kwargs):
            self.timeouts.append(timeout)
            if len(self.timeouts) <= self.failures:
                raise self.error("simulated")
            return "ok"

    session = FakeSession(failures=1)
    assert http_utils.get_with_connect_retry(session, "https://example.invalid", read_timeout=4.5) == "ok"
    assert session.timeouts == [(1.5, 4.5), (1.5, 4.5)]
    # Two short tries still end before the old single 3.5s connect window.
    assert 2 * http_utils.SEOUL_CONNECT_TIMEOUT <= 3.5
    session = FakeSession(failures=2)
    try:
        http_utils.get_with_connect_retry(session, "https://example.invalid", read_timeout=4.5)
    except requests.exceptions.ConnectTimeout:
        pass
    else:
        raise AssertionError("a second connect timeout must fail, not retry again")
    assert len(session.timeouts) == 2
    for error in (requests.exceptions.ReadTimeout, requests.exceptions.HTTPError):
        session = FakeSession(failures=1, error=error)
        try:
            http_utils.get_with_connect_retry(session, "https://example.invalid", read_timeout=4.5)
        except error:
            pass
        assert len(session.timeouts) == 1, f"{error.__name__} must not be retried"


def assert_search_stream_origin_contract(client):
    """Only the streamed search may go to the search server's own address, and only when configured."""
    assert 'soulib-search-stream' not in client.get("/search").get_data(as_text=True)
    js = (STATIC_DIR / "js" / "search.js").read_text(encoding="utf-8")
    assert "fetch(`${SEARCH_STREAM_ORIGIN}${SEARCH_API_ENDPOINT}?${params}&stream=1`" in js
    assert js.count("${SEARCH_STREAM_ORIGIN}") == 1, "the fallback request must stay on this site"
    origin = "https://soulib-test.asia-northeast3.run.app"
    saved = {name: os.environ.get(name) for name in ("SEARCH_STREAM_ORIGIN", "API_CORS_ALLOWED_ORIGINS")}
    try:
        os.environ["SEARCH_STREAM_ORIGIN"] = origin + "/"
        os.environ["API_CORS_ALLOWED_ORIGINS"] = "https://www.soulib.kr"
        page = client.get("/search").get_data(as_text=True)
        assert f'<meta name="soulib-search-stream" content="{origin}">' in page
        assert f'<link rel="preconnect" href="{origin}" crossorigin>' in page
        response = client.get("/api/live_search", headers={"Origin": "https://www.soulib.kr"})
        assert response.headers.get("Access-Control-Allow-Origin") == "https://www.soulib.kr"
        response = client.get("/api/live_search", headers={"Origin": "https://evil.example"})
        assert response.headers.get("Access-Control-Allow-Origin") is None
        os.environ["SEARCH_STREAM_ORIGIN"] = "javascript:alert(1)"
        assert 'soulib-search-stream' not in client.get("/search").get_data(as_text=True)
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def assert_live_smoke_shared_mode_contract():
    """A failed shared shelf save never blocks IndexNow; it warns or fails by one switch."""
    import contextlib
    import io
    sys.path.insert(0, str(ROOT_DIR / "scripts"))
    import live_smoke

    with patch.dict(os.environ, {}, clear=False):
        os.environ.pop(live_smoke.SHARED_MODE_ENV, None)
        assert live_smoke.shared_mode() == "block", "the shared shelf check blocks unless told to warn"
    assert live_smoke.shared_mode("warn") == "warn" and live_smoke.shared_mode(" BLOCK ") == "block"
    try:
        live_smoke.shared_mode("skip")
    except ValueError:
        pass
    else:
        raise AssertionError("an unknown shared shelf mode must stop the run")

    def unavailable(base, path, method="GET", payload=None, timeout=None):
        if path == "/api/shelves/share":
            return 503, b"", {"error": "shared_shelves_unavailable"}
        raise AssertionError(f"unexpected request {method} {path}")

    with TemporaryDirectory() as tmp, patch.object(live_smoke, "request", unavailable), \
            patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": str(Path(tmp) / "summary.md")}):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            assert live_smoke.run_shared_only("https://example.test", "warn") == 0
            assert live_smoke.run_shared_only("https://example.test", "block") == 1
        assert "::warning title=책장 공유 저장 안 됨::" in out.getvalue() and "503" in out.getvalue()
        assert "책장 공유 저장 안 됨" in (Path(tmp) / "summary.md").read_text(encoding="utf-8")
        assert "failed: 책장 공유 저장 안 됨" in err.getvalue()

    # Pages and search gate IndexNow; the shared shelf check comes after it, on its own.
    workflow = (ROOT_DIR / ".github" / "workflows" / "cloudrun-deploy.yml").read_text(encoding="utf-8")
    smoke_at = workflow.index('live_smoke.py "$PRODUCTION_BASE_URL" --skip-shared')
    indexnow_at = workflow.index("indexnow_submit.py")
    shared_at = workflow.index('live_smoke.py "$PRODUCTION_BASE_URL" --only-shared')
    assert smoke_at < indexnow_at < shared_at, "smoke -> IndexNow -> shared shelf check"
    assert re.search(r"SHELF_SHARE_SMOKE_MODE: (warn|block)\n", workflow[indexnow_at:shared_at])


def assert_indexnow_runs_without_app_packages():
    """The deploy job has only plain Python. A guide change once stopped the send on a missing package (12-31)."""
    from library_guides import get_library_guides

    code = (
        "import json, sys\n"
        "sys.modules.update({name: None for name in ('requests', 'flask', 'bs4', 'dotenv')})\n"
        "sys.path.insert(0, 'scripts')\n"
        "import indexnow_submit as s\n"
        "changed = 'web/data/library_guides_screen.json\\n' + s.CATALOG_REL\n"
        "s._git = lambda *args: changed if args[0] == 'diff' else '{}'\n"
        "print(json.dumps(s._changed_urls('x')))\n"
    )
    run = subprocess.run([sys.executable, "-c", code], cwd=ROOT_DIR, capture_output=True, text=True, check=False)
    assert run.returncode == 0, run.stderr
    urls = json.loads(run.stdout)
    sent = [url.rsplit("/", 1)[-1] for url in urls if "/libraries/" in url]
    assert sent == [guide["key"] for guide in get_library_guides()], sent
    assert any("/books/" in url for url in urls), "book pages should be sent too"


def assert_indexnow_base_contract():
    """IndexNow compares from the last release it went out for, so cancelled or failed runs lose nothing."""
    import contextlib
    import io
    import urllib.error
    sys.path.insert(0, str(ROOT_DIR / "scripts"))
    import indexnow_base
    import indexnow_submit

    with TemporaryDirectory() as tmp:
        repo = Path(tmp)

        def git(*args):
            return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.test", *args],
                                  cwd=repo, capture_output=True, text=True, check=True).stdout.strip()

        def push(slug):
            (repo / "content" / "blog").mkdir(parents=True, exist_ok=True)
            (repo / "content" / "blog" / f"{slug}.md").write_text(slug, encoding="utf-8")
            git("add", "-A")
            git("commit", "-q", "-m", slug)
            return git("rev-parse", "HEAD")

        git("init", "-q", "-b", "main")
        markers = []

        def marker(sha, branch="main", expired=False):
            return {"name": "indexnow-sent", "expired": expired,
                    "workflow_run": {"head_branch": branch, "head_sha": sha}}

        def release(before, accepted=True):
            """One release run as the workflow does it: pick the base, send, keep a marker on success."""
            head = git("rev-parse", "HEAD")
            base = indexnow_base.choose_base(markers, lambda sha: indexnow_base.commits_since(sha, cwd=repo))
            base = base or before
            with patch.object(indexnow_submit, "ROOT_DIR", repo):
                urls = indexnow_submit._changed_urls(base)
            if accepted:
                markers.append(marker(head))
            return base, sorted(url.rsplit("/", 1)[-1] for url in urls if "/blog/" in url)

        sent = push("s0")
        markers.append(marker(sent))

        # Three pushes in a row; the first two runs are cancelled, so they keep no marker.
        a, b = push("a1"), push("b1")
        c = push("c1")
        base, slugs = release(before=b)
        assert base == sent and slugs == ["a1", "b1", "c1"], (base, slugs)

        # The next run fails at IndexNow: no marker, so the run after it sends both pushes.
        push("d1")
        base, slugs = release(before=c, accepted=False)
        assert base == c and slugs == ["d1"]
        e = push("e1")
        base, slugs = release(before=git("rev-parse", "HEAD~1"))
        assert base == c and slugs == ["d1", "e1"], (base, slugs)

        # A normal single push compares from the release just before it.
        push("f1")
        base, slugs = release(before=e)
        assert base == e and slugs == ["f1"], (base, slugs)

        # A re-run of an old commit keeps a newer marker for it; the closest marked commit still wins.
        markers.append(marker(a))
        assert indexnow_base.choose_base(markers, lambda sha: indexnow_base.commits_since(sha, cwd=repo)) == git("rev-parse", "HEAD")

        # Expired markers and other branches are ignored; none left means the push's own "before".
        assert indexnow_base.choose_base([marker(a, expired=True), marker(a, branch="x")], lambda sha: 0) == ""
        assert indexnow_base.choose_base([], lambda sha: 0) == ""
        # Markers exist but none is in this history (rewritten history): send everything.
        assert indexnow_base.choose_base([marker("f" * 40)], lambda sha: indexnow_base.commits_since(sha, cwd=repo)) == "all"

    # A failed lookup never stops the release: it prints nothing and the caller falls back.
    with patch.object(indexnow_base, "_list_markers", side_effect=OSError("down")):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            indexnow_base.main()
        assert out.getvalue().strip() == ""

    # Submission counts as sent only when a batch is accepted by at least one endpoint.
    class Accepted:
        status = 202

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def refuse(request, timeout=None):
        raise urllib.error.HTTPError(request.full_url, 403, "no", {}, None)

    def naver_only(request, timeout=None):
        if "naver" in request.full_url:
            return Accepted()
        raise OSError("down")

    quiet = contextlib.redirect_stdout(io.StringIO())
    with quiet, patch.object(indexnow_submit.urllib.request, "urlopen", refuse):
        assert indexnow_submit._submit(["https://www.soulib.kr/blog"], "k") is False
    with contextlib.redirect_stdout(io.StringIO()), patch.object(indexnow_submit.urllib.request, "urlopen", naver_only):
        assert indexnow_submit._submit(["https://www.soulib.kr/blog"], "k") is True
    with contextlib.redirect_stdout(io.StringIO()), patch.object(indexnow_submit.urllib.request, "urlopen", refuse), \
            patch.object(indexnow_submit, "_fetch", return_value=indexnow_submit._key()), \
            patch.object(sys, "argv", ["indexnow_submit.py", "--all"]), \
            patch.object(indexnow_submit, "_sitemap_urls", return_value=["https://www.soulib.kr/blog"]):
        try:
            indexnow_submit.main()
            raise AssertionError("a refused submission must fail the step")
        except SystemExit as exc:
            assert exc.code and "did not accept" in str(exc.code)

    # The workflow keeps the marker only after IndexNow succeeded, and may list it.
    workflow = (ROOT_DIR / ".github" / "workflows" / "cloudrun-deploy.yml").read_text(encoding="utf-8")
    assert "actions: read" in workflow and "python scripts/indexnow_base.py" in workflow
    keep = workflow[workflow.index("name: Keep the IndexNow marker"):workflow.index("name: Check shared shelf save")]
    assert "if: steps.indexnow.outcome == 'success'" in keep and "name: indexnow-sent" in keep


def assert_dns_fallback_contract():
    """A momentary name-lookup failure for a library falls back only to an address proven by its certificate."""
    import contextlib
    import io
    import socket as _socket
    import ssl as _ssl
    from datetime import date as _date
    from utils import dns_fallback
    import urllib3.util.connection as u3conn

    assert u3conn.create_connection is dns_fallback.create_connection, "requests must go through the fallback"
    assert "ebook.dongjak.go.kr" in dns_fallback._hosts and "elib.seoul.go.kr" in dns_fallback._hosts

    class Sock:
        def __init__(self, peer):
            self.peer = peer

        def getpeername(self):
            return (self.peer, 443)

    calls = []
    plan = []  # what each lookup by name does: "ok:<ip>", "again", "again-slow", "noname"

    def original(address, timeout=None, source_address=None, socket_options=None):
        host, port = address
        calls.append(host)
        if host[0].isdigit():
            return Sock(host)
        step = plan.pop(0)
        if step.startswith("ok:"):
            return Sock(step[3:])
        if step == "again-slow":
            time.sleep(0.05)
        if step in ("again", "again-slow"):
            raise _socket.gaierror(_socket.EAI_AGAIN, "Temporary failure in name resolution")
        raise _socket.gaierror(_socket.EAI_NONAME, "Name or service not known")

    host = "ebook.dongjak.go.kr"
    verified = {}

    def connect(steps, port=443, seed=None, quick=0.5):
        calls.clear()
        plan[:] = steps
        with patch.object(dns_fallback, "_original_create_connection", original), \
                patch.object(dns_fallback, "_seed", seed or {}), \
                patch.object(dns_fallback, "QUICK_FAILURE_SEC", quick), \
                patch.object(dns_fallback, "_verified", lambda h, a, p, t: verified.get(a, False)), \
                contextlib.redirect_stdout(io.StringIO()):
            return dns_fallback.create_connection((host, port), 2)

    dns_fallback._reset_for_tests()
    # Other hosts are not touched at all.
    with patch.object(dns_fallback, "_original_create_connection", original):
        plan[:] = ["again"]
        try:
            dns_fallback.create_connection(("example.com", 443), 2)
            raise AssertionError("non-library hosts must fail as before")
        except _socket.gaierror:
            pass

    # A normal lookup is remembered.
    assert connect(["ok:210.99.187.106"]).peer == "210.99.187.106" and calls == [host]
    # A quick temporary failure is asked once more.
    assert connect(["again", "ok:210.99.187.106"]).peer == "210.99.187.106" and calls == [host, host]
    # Two failures: the remembered address, after its certificate check.
    verified["210.99.187.106"] = True
    assert connect(["again", "again"]).peer == "210.99.187.106" and calls == [host, host, "210.99.187.106"]
    # A slow failure is not repeated: straight to the remembered address (search time not doubled).
    assert connect(["again-slow"], quick=0.01).peer == "210.99.187.106" and calls == [host, "210.99.187.106"]
    # A server that just started uses the file.
    dns_fallback._reset_for_tests()
    assert connect(["again", "again"], seed={host: ["210.99.187.106"]}).peer == "210.99.187.106"
    # A remembered address that fails the certificate check is never used: the lookup error stands.
    dns_fallback._reset_for_tests()
    verified.clear()
    for steps, kwargs in ((["again", "again"], {"seed": {host: ["203.0.113.9"]}}),
                          (["noname"], {"seed": {host: ["210.99.187.106"]}}),
                          (["again", "again"], {"seed": {host: ["210.99.187.106"]}, "port": 80})):
        verified["210.99.187.106"] = True
        try:
            connect(steps, **kwargs)
            raise AssertionError(f"must not connect: {steps} {kwargs}")
        except _socket.gaierror:
            assert not any(c[0].isdigit() for c in calls), calls
        verified.clear()

    # The certificate check itself: a TLS server that is not the library (untrusted or other name) is refused.
    with TemporaryDirectory() as tmp:
        key, cert = Path(tmp) / "k.pem", Path(tmp) / "c.pem"
        made = subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(key),
                               "-out", str(cert), "-days", "1", "-subj", "/CN=library.test",
                               "-addext", "subjectAltName=DNS:library.test"], capture_output=True)
        if made.returncode == 0:
            server_ctx = _ssl.SSLContext(_ssl.PROTOCOL_TLS_SERVER)
            server_ctx.load_cert_chain(str(cert), str(key))
            listener = _socket.socket()
            listener.bind(("127.0.0.1", 0))
            listener.listen(8)
            port = listener.getsockname()[1]
            stop = threading.Event()

            def serve():
                listener.settimeout(0.2)
                while not stop.is_set():
                    try:
                        conn, _ = listener.accept()
                    except OSError:
                        continue
                    try:
                        server_ctx.wrap_socket(conn, server_side=True).close()
                    except (OSError, _ssl.SSLError):
                        conn.close()

            thread = threading.Thread(target=serve, daemon=True)
            thread.start()
            real_default = _ssl.create_default_context

            def trusting(*args, **kwargs):
                ctx = real_default(*args, **kwargs)
                ctx.load_verify_locations(str(cert))
                return ctx
            try:
                dns_fallback._reset_for_tests()
                assert dns_fallback._verified("library.test", "127.0.0.1", port, 2) is False, "untrusted certificate"
                with patch.object(dns_fallback.ssl, "create_default_context", trusting):
                    dns_fallback._reset_for_tests()
                    assert dns_fallback._verified("library.test", "127.0.0.1", port, 2) is True
                    assert dns_fallback._verified("ebook.dongjak.go.kr", "127.0.0.1", port, 2) is False, "other host"
            finally:
                stop.set()
                thread.join(2)
                listener.close()
                dns_fallback._reset_for_tests()

    # The address file: readable, dated, and ignored once too old or broken.
    seed = dns_fallback.load_seed()
    data = json.loads(dns_fallback.ADDRESS_FILE.read_text(encoding="utf-8"))
    assert data["hosts"].get(host) and datetime.strptime(data["checked"], "%Y-%m-%d")
    if not seed:
        print("warning: web/data/library_addresses.json is older than the fallback accepts; "
              "run scripts/refresh_library_addresses.py")
    with TemporaryDirectory() as tmp:
        old = Path(tmp) / "a.json"
        old.write_text(json.dumps({"checked": "2026-01-01", "hosts": {host: ["1.2.3.4"]}}), encoding="utf-8")
        assert dns_fallback.load_seed(old, today=_date(2026, 3, 1)) == {host: ["1.2.3.4"]}
        assert dns_fallback.load_seed(old, today=_date(2027, 1, 1)) == {}
        old.write_text("{", encoding="utf-8")
        assert dns_fallback.load_seed(old) == {}

    # The public answer names the error kind only; the address and message go to the server log.
    import requests as _requests
    from urllib3.exceptions import MaxRetryError, NameResolutionError
    from live_search.connectors.kyobo import KyoboNewConnector
    failure = _requests.ConnectionError(MaxRetryError(None, "/elibrary-front/search/searchList.ink?schTxt=SECRETQ",
        NameResolutionError(host, None, _socket.gaierror(-3, "Temporary failure in name resolution"))))
    logged = []
    with patch.object(KyoboNewConnector, "search_library", side_effect=failure), \
            patch.object(live_service, "log_line", logged.append), \
            patch.object(live_service, "_breaker_record", lambda *a, **k: None):
        _results, diagnostics = live_service._search_libraries("논어", "title", ["dongjak"], [])
    errors = diagnostics[0]["errors"]
    assert errors == [{"library_code": "dongjak", "platform": "Kyobo_New", "error": "name_resolution"}], errors
    public = json.dumps(diagnostics, ensure_ascii=False)
    assert "dongjak.go.kr" not in public and "Errno" not in public and "SECRETQ" not in public
    detail = [line for line in logged if line.startswith("[live_search error]")]
    assert detail and "Temporary failure in name resolution" in detail[0], detail
    assert "SECRETQ" not in detail[0] and "dongjak.go.kr" not in detail[0]
    for kind, exc in (("connect_timeout", _requests.ConnectTimeout("x")), ("timeout", _requests.ReadTimeout("x")),
                      ("connection_failed", _requests.ConnectionError("x")), ("search_failed", ValueError("x"))):
        assert live_service._public_error(exc) == kind, kind


def main():
    shared_shelves_tmp = Path(os.environ["SHARED_SHELVES_FILE"])
    shared_shelves_tmp.unlink(missing_ok=True)
    client = app.test_client()
    assert_live_search_failure_contract()
    assert_search_deadline_contract()
    assert_detail_deadline_contract()
    assert_detail_same_card_contract()
    assert_representative_edition_contract()
    assert_author_variant_contract()
    assert_not_held_notice_contract()
    assert_css_braces_balanced()
    assert_status_budget_cache_contract()
    assert_seo_public_projection_contract()
    assert_partial_provenance_contract()
    assert_book_holdings_contract(client)
    assert_usage_limits_contract(client)
    assert_seoul_connect_retry_contract()
    assert_search_stream_origin_contract(client)
    assert_live_smoke_shared_mode_contract()
    assert_indexnow_runs_without_app_packages()
    assert_indexnow_base_contract()
    assert_dns_fallback_contract()

    cover_choice = merge_live_results(
        [
            LiveSearchResult(
                title="표지 품질 테스트",
                author="테스터",
                platform="Bookcube",
                image_url="https://cdn.example.com/thumb/cover_90.jpg",
            ),
            LiveSearchResult(
                title="표지 품질 테스트",
                author="테스터",
                platform="SeoulLibrary",
                image_url="https://cdn.example.com/cover_m_480.jpg",
                image_candidates=[{"url": "https://cdn.example.com/cover_m_480.jpg", "hint": "medium"}],
                identifiers={"content_id": "cover-smoke"},
            ),
        ]
    )[0]
    if cover_choice.get("image_url") != "https://cdn.example.com/cover_m_480.jpg":
        raise AssertionError(f"cover representative did not prefer higher-quality candidate: {cover_choice}")
    if not cover_choice.get("image_candidates"):
        raise AssertionError("cover candidates were not preserved during live-result merge")

    landing = assert_response(client, "/")
    landing_body = landing.get_data(as_text=True)
    if "landing-shell" not in landing_body:
        raise AssertionError("landing page did not render expected markup")
    if "<title>전자책 검색·무료 대출 - 서울 전자도서관 통합검색 | Soulib</title>" not in landing_body:
        raise AssertionError("landing page title should lead with 전자책 검색·무료 대출, then 전자도서관 통합검색")
    if '<h1 class="landing-title">서울 전자도서관 통합검색</h1>' not in landing_body:
        raise AssertionError("the visible home heading stays as it is; only the search title changed")
    # Below the first screen (design phase 2 ①, 12-17): one '우리 구 전자도서관' section whose tiles are
    # real links to all 27 guides — 25 districts in 가나다순, then 서울도서관 and 교육청, one tile each —
    # and the old three small links and the book list are gone (the books stay reachable from /books).
    directory = landing_body[landing_body.index('class="home-directory"'):]
    guide_links = re.findall(r'<a href="/libraries/([a-z]+)">([^<]+)</a>', directory)
    if len(guide_links) != 27 or [key for key, _ in guide_links[-2:]] != ["seoul", "sen"]:
        raise AssertionError(f"home should link all 27 guides, 서울도서관·교육청 last: {guide_links[-3:]}")
    district_keys = [key for key, _ in guide_links[:25]]
    import home_links as _home_links
    expected_keys = [guide["key"] for guide in _home_links.home_guides() if guide["key"] not in ("seoul", "sen")]
    if district_keys != expected_keys or guide_links[0][1] != "강남" or dict(guide_links)["junggu"] != "중구":
        raise AssertionError(f"home district tiles should be in 가나다 order with short names: {guide_links[:3]}")
    if "우리 구 전자도서관" not in directory or 'href="/digital-library-search"' not in directory:
        raise AssertionError("home section should keep its title and the '처음이라면' text button")
    if re.search(r'href="/books/', landing_body) or "landing-guide-link" in landing_body:
        raise AssertionError("home should no longer carry the three small links or the book list")
    if landing_body.index('class="landing-search"') > landing_body.index('class="home-directory"'):
        raise AssertionError("home links should sit below the search form")
    # Bottom menu: 홈 · 서재 · [검색] · 도서관 · 더보기, real links, with the tab named for analytics.
    nav = landing_body[landing_body.index('<nav class="bottom-nav'):]
    nav = nav[:nav.index("</nav>")]
    if re.findall(r'href="([^"]+)" aria-label="[^"]+" data-nav-tab="([a-z]+)"', nav) != [
            ("/", "home"), ("/my-shelf", "shelf"), ("/search", "search"), ("/libraries", "libraries"), ("/more", "more")]:
        raise AssertionError("bottom menu should be 홈 · 서재 · 검색 · 도서관 · 더보기")
    for path, tab in (("/libraries", "libraries"), ("/libraries/gangnam", "libraries"), ("/blog", "more"),
                      ("/reports", "more"), ("/digital-library-search", "more"), ("/books", "more"), ("/search", "search")):
        page_nav = assert_response(client, path).get_data(as_text=True)
        if not re.search(rf'nav-item-{tab} is-active"', page_nav):
            raise AssertionError(f"{path} should light the {tab} tab")
    more = assert_response(client, "/more").get_data(as_text=True)
    if 'content="noindex,follow"' not in more or 'nav-item-more is-active' not in more:
        raise AssertionError("/more should be noindex and light the 더보기 tab")
    if re.findall(r'<a class="more-row" href="([^"]+)" data-more-item="([a-z_]+)"', more) != [
            ("/digital-library-search", "how_to"), ("/libraries", "libraries"), ("/blog", "blog"), ("/books", "books"), ("/reports", "reports")]:
        raise AssertionError("더보기 rows changed")
    if "/about" in more or "/privacy" in more:
        raise AssertionError("더보기 should not link pages that do not exist")
    import home_links
    fake_books = [{"slug": f"b{i}", "title": f"책{i}", "snapshot": {"holding_count": 30 - i}} for i in range(30)]
    fake_books.append({"slug": "no-snapshot", "title": "x"})
    picked = [book["slug"] for book in home_links.pick_books(
        fake_books, ["b20", "missing", "no-snapshot", "b21", "b20"], {"b25": 3, "b26": 3, "b5": 1}, limit=16)]
    # Searched-for books first (up to half), then today's lendable count, ties by holdings.
    if picked[:5] != ["b20", "b21", "b25", "b26", "b5"] or len(picked) != 16 or len(set(picked)) != 16:
        raise AssertionError(f"home book pick order changed: {picked}")
    if [book["slug"] for book in home_links.pick_books(fake_books, [], {}, limit=3)] != ["b0", "b1", "b2"]:
        raise AssertionError("without a fresh loan record the most-held books fill the home list")
    # Books Google already shows are skipped, pinned or not: the links are for unindexed pages.
    if [book["slug"] for book in home_links.pick_books(fake_books, ["b20"], {}, limit=3, skip={"b0", "b20"})] != ["b1", "b2", "b3"]:
        raise AssertionError("home book pick should skip books listed as already in Google")
    # The daily book list lives on /libraries now (design phase 2 ①): the same pick, as real links in
    # the HTML the server sends (not folded away, not loaded by a script), 12-20 distinct books, none
    # that Google already shows.
    libraries_body = assert_response(client, "/libraries").get_data(as_text=True)
    today_section = libraries_body.split('id="guide-today-books-title"', 1)[1].split("</section>", 1)[0] if 'id="guide-today-books-title"' in libraries_body else ""
    book_links = re.findall(r'<li><a href="/books/([^"]+)">', today_section)
    if "<details" in today_section or " hidden" in today_section or book_links != [book["slug"] for book in home_links.home_books()]:
        raise AssertionError(f"/libraries should link the daily book list as plain links: {book_links[:3]}")
    if not 12 <= len(book_links) <= 20 or len(set(book_links)) != len(book_links):
        raise AssertionError(f"/libraries should link 12-20 distinct book pages: {len(book_links)}")
    fresh = home_links.daily_books()[1]
    if (">오늘 빌리기 좋은 전자책</h2>" in libraries_body) != fresh or ">빌리기 좋은 전자책</h2>" not in libraries_body.replace(">오늘 빌리기", ">빌리기"):
        raise AssertionError("the book list says 오늘 only while the morning loan record is fresh")
    import app_search as _app_search
    from unittest import mock as _mock
    with _mock.patch.object(_app_search, "daily_books", return_value=([{"slug": "x", "title": "엑스"}], False)):
        stale = assert_response(client, "/libraries").get_data(as_text=True)
    if '<h2 id="guide-today-books-title">빌리기 좋은 전자책</h2>' not in stale:
        raise AssertionError("an old loan record should drop 오늘 from the book list title")
    in_google = set(home_links._in_google_slugs())
    if not in_google or in_google & set(book_links):
        raise AssertionError(f"/libraries should not link books already in Google: {sorted(in_google & set(book_links))}")
    if [guide["key"] for guide in home_links.home_guides()][:3] != ["seoul", "sen", "gangnam"]:
        raise AssertionError("home guide links: 서울도서관, 교육청, then 강남구 first in 가나다순")
    if "서울 전자도서관 통합검색" not in landing_body:
        raise AssertionError("landing page should keep the original visible headline")
    if "Soulib - 전자도서관 검색" in landing_body:
        raise AssertionError("landing page should not replace the service name with SEO keywords")
    if "landing-seo-summary" in landing_body:
        raise AssertionError("landing page should not render verbose SEO summary")
    if '"@type": "WebSite"' not in landing_body or "SearchAction" not in landing_body:
        raise AssertionError("landing page did not render site search structured data")

    search = assert_response(client, "/search")
    search_body = search.get_data(as_text=True)
    if "search-page" not in search_body:
        raise AssertionError("search page did not render expected markup")
    if "<title>검색 - 서울시 전자도서 통합검색</title>" not in search_body:
        raise AssertionError("search page title should keep the service name")
    if "책 제목이나 저자를 검색하세요." not in search_body:
        raise AssertionError("search page should keep the concise empty state")
    # The search box and its result views are not landing pages (title-fix-8, 8).
    for path in ("/search", "/search?q=" + quote("소년이 온다"), "/search?q=x&loan=1"):
        if '<meta name="robots" content="noindex,follow">' not in client.get(path).get_data(as_text=True):
            raise AssertionError(f"{path} should be noindex,follow")
    home_body = client.get("/").get_data(as_text=True)
    if '서울 전자도서관 27곳의 전자책을 한 번에 검색하고, 무료로 빌릴 수 있는 도서관을 보여 줍니다. 서울도서관에서 대출 중인 책도 구 전자도서관에서 빌릴 수 있는지 바로 확인하세요.' not in home_body:
        raise AssertionError("home page should carry the agreed search description")
    if "search.js?v=live20261223b1" not in search_body:
        raise AssertionError("search page should use the current search asset")
    if search_body.find("my_availability.js?v=20261218b2") < 0 or search_body.find("my_availability.js") > search_body.find("search.js?v="):
        raise AssertionError("search page should load the saved-library availability line before search.js")
    live_detail_template = (ROOT_DIR / "web" / "templates" / "live_book.html").read_text(encoding="utf-8")
    if "내 도서관 먼저" in live_detail_template or 'title.textContent = "내 도서관";' not in live_detail_template:
        raise AssertionError("detail page should show saved libraries in their own 내 도서관 row")
    # Owner 12-19: every library is a tile in view, on loan included; no list, tabs or fold.
    if "data-lib-tabs" in live_detail_template or "libFold" in live_detail_template:
        raise AssertionError("book page should show every library as a tile, without tabs or a fold")

    blog = assert_response(client, "/blog")
    blog_body = blog.get_data(as_text=True)
    posts = get_blog_posts()
    if not posts:
        raise AssertionError("blog smoke test requires at least one published post")
    if "blog-home" not in blog_body or "blog-local-nav" not in blog_body or '<details class="blog-nav-disclosure blog-search-panel">' not in blog_body:
        raise AssertionError("blog page did not render the blog header and search")
    if 'name="blog_q"' not in blog_body or 'action="/blog"' not in blog_body:
        raise AssertionError("blog search should keep GET /blog?blog_q=")
    blog_categories = get_blog_categories(posts)
    assert_blog_topic_links(blog_body, "/blog", blog_categories)
    # Topics appear once on list pages: no hamburger menu, no bottom topic cards, no starter block or dark feature.
    # Topics are one row of full names; the front page highlights only the newest post, once.
    if ">수상작·베스트셀러</a>" not in blog_body or "blog-topic-tail" in blog_body:
        raise AssertionError("blog topic tabs should show full topic names in one row")
    feature_count = min(3, len(posts))
    if blog_body.count('class="blog-feature-card') != feature_count or "최신 글" not in blog_body:
        raise AssertionError(f"blog front page should show the newest {feature_count} posts as editorial cards")
    if ('class="blog-feature-controls"' in blog_body) != (feature_count > 1) or (feature_count > 1 and 'aria-label="다음 카드"' not in blog_body):
        raise AssertionError("blog editorial cards should have named previous/next controls only when there is more than one card")
    for removed in ('blog-topic-panel', "blog-category-section", "blog-starter", "is-feature", "data-tint-src", "blog_tint.js", "blog-filter-head"):
        if removed in blog_body:
            raise AssertionError(f"blog list should not render duplicate or decorative block {removed}")
    if "blog-primary-list" not in blog_body:
        raise AssertionError("blog page did not render the latest-post-first article list")
    rendered_blog_cards = blog_primary_cards(blog_body)
    if not rendered_blog_cards:
        raise AssertionError("blog page did not render blog post cards")
    featured_hrefs = re.findall(r'<a class="blog-feature-card(?: has-photo)?" href="(/blog/[^\"]+)"', blog_body)
    if featured_hrefs != [f"/blog/{post['slug']}" for post in posts[:feature_count]]:
        raise AssertionError("blog home carousel should still contain the newest posts in their original order")
    assert_blog_home_sections(blog_body, posts)
    sparse_posts = [post for post in posts if post.get("topic") == "trending"][:4]
    if len(sparse_posts) == 4:
        sparse_posts[-1] = dict(sparse_posts[-1], photo=None, books=[], image="")
        with patch.object(app_search, "get_blog_posts", return_value=sparse_posts):
            assert_blog_home_sections(assert_response(client, "/blog").get_data(as_text=True), sparse_posts)
    newest_date = max(post.get("date") or "" for post in posts)
    if rendered_blog_cards[0].get("date") != newest_date:
        raise AssertionError(
            "blog page first card should use the newest post date: "
            f"expected {newest_date}, got {rendered_blog_cards[0].get('date')}"
        )
    assert_blog_post_og_url(client, posts)
    assert_blog_images_load(client)
    assert_blog_featured_photos(client, posts)
    assert_blog_topic_formats(client, posts)
    guide_blog = assert_response(client, "/blog/category/guide")
    guide_blog_body = guide_blog.get_data(as_text=True)
    if "blog-primary-list" not in guide_blog_body or "서울온 도서관 회원증 등록부터 전자책 대출까지" not in guide_blog_body:
        raise AssertionError("blog category filter did not render guide posts")
    for category in blog_categories:
        topic_path = f"/blog/category/{category['slug']}"
        topic_body = assert_response(client, topic_path).get_data(as_text=True)
        assert_blog_topic_links(topic_body, topic_path, blog_categories)
        topic_cards = blog_primary_cards(topic_body)
        own_posts = [post for post in posts if post.get("topic") == category["slug"]]
        expected_topic = [f"/blog/{post['slug']}" for post in own_posts]
        if [card["href"] for card in topic_cards] != expected_topic:
            raise AssertionError(f"{topic_path} should list exactly its own posts in date order")
        if 'class="blog-row-meta"' in topic_body and f"<span>{category['title']}</span>" in topic_body.split("blog-primary-list", 1)[1]:
            raise AssertionError(f"{topic_path} should not repeat its own topic label on every row")
        if 'class="blog-feature' in topic_body:
            raise AssertionError(f"{topic_path} should not highlight a latest post")
        if 'class="blog-discoveries"' in topic_body or 'class="blog-recent-heading"' in topic_body:
            raise AssertionError(f"{topic_path} should not show blog home discoveries")
        if f'<title>{category["meta_title"]} - Soulib 블로그</title>' not in topic_body:
            raise AssertionError(f"{topic_path} lost its search title")
    for legacy_path, target in (("/blog?category=library", "/blog/category/guide"), ("/blog?category=guide", "/blog/category/guide"), ("/blog?category=themes", "/blog/category/themes")):
        legacy = client.get(legacy_path)
        if legacy.status_code != 301 or not legacy.headers.get("Location", "").endswith(target):
            raise AssertionError(f"legacy blog category {legacy_path} should 301 to {target}")
    books_only = assert_response(client, "/blog?category=recommendations").get_data(as_text=True)
    book_hrefs = [f"/blog/{post['slug']}" for post in posts if post.get("category_slug") == "recommendations"]
    if [card["href"] for card in blog_primary_cards(books_only)] != book_hrefs or 'class="blog-discoveries"' in books_only or 'class="blog-recent-heading"' in books_only:
        raise AssertionError("legacy recommendations should keep the original chronological books-only list")
    assert_response(client, "/blog/category/not-a-topic", expected_status=404)
    from blog_posts import _render_chart, _render_video, keep_particles
    # A closing bracket keeps its particle on the same line (one no-wrap span), never inside a tag,
    # and no invisible characters anywhere: copying and the blog search see the words as written.
    if keep_particles('<p>「파반느」로 <a href="/b/『x』가">『요절』과</a> (2021)부터 』 가</p>') != (
            '<p><span class="keep-together">「파반느」로</span> <a href="/b/『x』가">'
            '<span class="keep-together">『요절』과</span></a> <span class="keep-together">(2021)부터</span> 』 가</p>'):
        raise AssertionError("keep_particles should wrap closing brackets with the following Hangul, in text only")
    import book_stories
    for _post in get_blog_posts():
        if "\u2060" in _post["html"]:
            raise AssertionError(f"blog post {_post['slug']} carries an invisible word joiner")
    for _slug in book_stories.story_slugs():
        _story = book_stories.get_book_story(_slug)
        if _story and "\u2060" in _story["html"]:
            raise AssertionError(f"book story {_slug} carries an invisible word joiner")
    for _query in ("파반느」로", "영화 「파반느」로 옮겨졌고"):
        if "/blog/park-jungmin-recommended-books" not in assert_response(client, "/blog?blog_q=" + quote(_query)).get_data(as_text=True):
            raise AssertionError(f"blog search should still find words around a bracket: {_query}")
    video = _render_video("[[youtube:dQw4w9WgXcQ|공식 예고편]]") or ""
    if 'data-youtube-id="dQw4w9WgXcQ"' not in video or "<iframe" in video or 'src="https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg"' not in video:
        raise AssertionError("youtube token should render a tap-to-play card with the YouTube thumbnail, without loading the player")
    if _render_video("[[youtube:bad id|x]]") is not None:
        raise AssertionError("invalid youtube ids must not render")
    chart = _render_chart("[[chart:시청률|%|1회=10.1;6회=14.6|닐슨코리아|https://example.com/a]]") or ""
    if 'class="blog-chart"' not in chart or "14.6%" not in chart or "닐슨코리아" not in chart:
        raise AssertionError("chart token should render bars with values and a source")
    if _render_chart("[[chart:x|%|no-numbers|y]]") is not None:
        raise AssertionError("chart token without numbers must not render")
    themes_body = assert_response(client, "/blog/category/themes").get_data(as_text=True)
    if "겨울방학" not in themes_body or not re.search(r'rel="canonical" href="[^"]*/blog/category/themes"', themes_body):
        raise AssertionError("themes topic page should list theme posts with its own canonical URL")
    if "<title>방학 권장도서·상황별 추천 전자책 - Soulib 블로그</title>" not in themes_body:
        raise AssertionError("topic page should use its own search title")
    trending_body = assert_response(client, "/blog/category/trending").get_data(as_text=True)
    if "겨울방학 권장도서" in trending_body:
        raise AssertionError("trending topic page should not list theme posts")
    for post in get_blog_posts():
        if post.get("category_slug") == "recommendations" and post.get("topic") not in {"trending", "awards", "celebrity", "themes"}:
            raise AssertionError(f"book post {post['slug']} has no reader-facing topic")
    searched_blog = assert_response(client, f"/blog?blog_q={quote('서울온')}")
    searched_blog_body = searched_blog.get_data(as_text=True)
    if "blog-primary-list" not in searched_blog_body or "서울온 도서관 회원증 등록부터 전자책 대출까지" not in searched_blog_body:
        raise AssertionError("blog search did not render matching posts")
    searched_cards = blog_primary_cards(searched_blog_body)
    if searched_blog_body.count('class="blog-search-status"') != 1 or f"검색 결과 {len(searched_cards)}편" not in searched_blog_body:
        raise AssertionError("blog search should show its result count once near the search field")
    if '<details class="blog-nav-disclosure blog-search-panel" open>' not in searched_blog_body or 'value="서울온"' not in searched_blog_body or "autofocus" in searched_blog_body:
        raise AssertionError("blog search results should show the query without forcing focus")
    if 'class="blog-feature' in searched_blog_body:
        raise AssertionError("blog search results should not highlight a latest post")
    if 'aria-current="page"' in searched_blog_body.split("blog-primary-list", 1)[0]:
        raise AssertionError("blog search results should not mark a topic as the current page")
    empty_search = assert_response(client, f"/blog?blog_q={quote('없는검색어' * 20)}").get_data(as_text=True)
    if empty_search.count('class="blog-search-status"') != 1 or "에 맞는 글이 없어요" not in empty_search or blog_primary_cards(empty_search):
        raise AssertionError("blog search with no match should say so once and list nothing")
    if 'value="' + ("없는검색어" * 20)[:80] + '"' not in empty_search:
        raise AssertionError("blog search should keep the (trimmed) query in the field")
    blank_search = assert_response(client, "/blog?blog_q=+").get_data(as_text=True)
    if "blog-search-status" in blank_search or len(blog_primary_cards(blank_search)) != len(posts):
        raise AssertionError("blank blog search should show the full list without a status line")
    if "/static/img/blog/seoul-on/seoul-on-google-play.png" not in searched_blog_body:
        raise AssertionError("SeoulOn search result did not render SeoulOn-specific visual")
    ebook_search_blog = assert_response(client, "/blog/seoul-ebook-library-search-guide")
    ebook_search_body = ebook_search_blog.get_data(as_text=True)
    if "<h1>서울 전자도서관에서 책 찾는 법</h1>" not in ebook_search_body:
        raise AssertionError("seoul ebook library search guide post did not render")
    if "blog-highlight" not in ebook_search_body or "<strong>" not in ebook_search_body:
        raise AssertionError("seoul ebook library search guide did not render emphasis markup")
    if "/static/img/blog/guide-screens/soulib-search-results.png" not in ebook_search_body:
        raise AssertionError("seoul ebook library search guide did not render search screenshot")
    assert_deleted_blog_posts(client)
    sf_rec_blog = assert_response(client, "/blog/sf-ebook-starter-recommendations")
    sf_rec_body = sf_rec_blog.get_data(as_text=True)
    post_nav = sf_rec_body.split('class="blog-post-head', 1)[0]
    if "blog-topic-panel" not in post_nav or "blog-search-panel" not in post_nav or "<summary" not in post_nav:
        raise AssertionError("blog post header should keep the search and topic buttons")
    if 'aria-current="page"' in post_nav or "is-active" in post_nav or 'class="blog-topics"' in post_nav:
        raise AssertionError("blog post header should not mark 전체 or a topic as the current page")
    if "blog-search-card" not in sf_rec_body:
        raise AssertionError("SF recommendation post did not render Soulib search cards")
    if "blog-search-card-kicker" in sf_rec_body or ">Soulib 검색<" in sf_rec_body:
        raise AssertionError("SF recommendation search cards should not render redundant kicker text")
    if "/search?q=%EB%A7%88%EC%85%98&amp;field=title&amp;refine=%EC%95%A4%EB%94%94%20%EC%9C%84%EC%96%B4" not in sf_rec_body:
        raise AssertionError("SF recommendation post should link to title search with author refine")
    if 'data-search-query="마션"' not in sf_rec_body or "blog-search-card-cover" not in sf_rec_body:
        raise AssertionError("SF recommendation post did not render cover-ready search cards")
    if 'data-cover-url="/static/img/blog/book-covers/martian.jpg"' not in sf_rec_body:
        raise AssertionError("SF recommendation post did not render local book cover for search cards")
    if "/static/img/blog/recommendations/sf-next-read/hero-cover-set.png" not in sf_rec_body:
        raise AssertionError("SF recommendation post did not render recommendation-specific cover")
    # Cards that open a book page get the shelf button with that page's title/author;
    # search-linked cards stay a single link. Shelf code loads lazily, not as page scripts.
    if "data-blog-shelf" in sf_rec_body.split('data-search-query="마션"', 1)[1].split("</a>", 1)[0] + (
        sf_rec_body.split('data-search-query="마션"', 1)[1].split("</a>", 1)[1][:40]
    ):
        raise AssertionError("search-linked blog cards should not get a shelf button")
    suneung_body = assert_response(client, "/blog/after-suneung-first-books").get_data(as_text=True)
    demian = suneung_body.split('href="/books/%EB%8D%B0%EB%AF%B8%EC%95%88"', 1)[1].split("</div>", 1)[0]
    if ('class="blog-shelf-btn" type="button" data-blog-shelf data-title="데미안" data-author="헤르만 헤세"' not in demian
            or 'data-url="/books/%EB%8D%B0%EB%AF%B8%EC%95%88"' not in demian or 'aria-label="데미안 내 서재에 담기"' not in demian):
        raise AssertionError("book-page blog card should carry a shelf button for the same book")
    if "js/blog_shelf.js?v=20261214b" not in suneung_body or 'data-shelf-src="/static/js/shelf_storage.js' not in suneung_body:
        raise AssertionError("blog post should load the shelf button script with lazy shelf sources")
    if '<script src="/static/js/shelf_storage.js' in suneung_body or '<script src="/static/js/shelf_picker.js' in suneung_body:
        raise AssertionError("blog post should not load shelf code up front")
    if "project-hail-mary-official-poster" in sf_rec_body or "blog-post-cover is-external" in sf_rec_body:
        raise AssertionError("recommendation posts should not use an external poster as the representative image")
    if "blog_search_cards.js" not in sf_rec_body:
        raise AssertionError("blog post page did not include search card cover hydration script")
    if "blog_search_cards.js?v=20260527e" not in sf_rec_body:
        raise AssertionError("blog post page should use the current search card hydration asset")
    card_js = assert_response(client, "/static/js/blog_search_cards.js?v=20260527e").get_data(as_text=True)
    if 'field: "title_author"' in card_js or 'field: "title"' not in card_js:
        raise AssertionError("blog search card hydration should use title search with refine, not title_author")
    commute_rec_body = assert_response(client, "/blog/commute-mystery-ebook-recommendations").get_data(as_text=True)
    if "/search?q=%EC%9A%A9%EC%9D%98%EC%9E%90%20X%EC%9D%98%20%ED%97%8C%EC%8B%A0&amp;field=title&amp;refine=%ED%9E%88%EA%B0%80%EC%8B%9C%EB%85%B8%20%EA%B2%8C%EC%9D%B4%EA%B3%A0" not in commute_rec_body:
        raise AssertionError("commute mystery cards should not concatenate title and author in the search query")
    if "blog-advice-fit" in commute_rec_body or "blog-advice-skip" in commute_rec_body:
        raise AssertionError("recommendation posts should keep book-fit copy in plain paragraphs")
    if "search-project-hail-mary" in commute_rec_body or "detail-project-hail-mary" in commute_rec_body:
        raise AssertionError("unrelated recommendation posts must not reuse Project Hail Mary screenshots")
    recommendation_covers = {
        "/blog/commute-mystery-ebook-recommendations": "/static/img/blog/recommendations/commute-mystery/hero-cover-set.png",
        "/blog/ebook-business-starter-recommendations": "/static/img/blog/recommendations/business-starter/hero-cover-set.png",
        "/blog/family-ebook-candidates-for-parent-child-reading": "/static/img/blog/recommendations/family-reading/hero-cover-set.png",
        "/blog/korean-fiction-ebook-starter-recommendations": "/static/img/blog/recommendations/korean-fiction-starter/hero-cover-set.png",
    }
    for path, cover in recommendation_covers.items():
        body = assert_response(client, path).get_data(as_text=True)
        if cover not in body:
            raise AssertionError(f"{path} did not render recommendation-specific cover {cover}")
        if path == "/blog/korean-fiction-ebook-starter-recommendations" and (
            'data-cover-url="/static/img/blog/book-covers/bright-night.jpg"' not in body
        ):
            raise AssertionError("Korean fiction recommendation did not render the local Bright Night cover")
    family_rec_body = assert_response(client, "/blog/family-ebook-candidates-for-parent-child-reading").get_data(as_text=True)
    if "아름다운 아이" not in family_rec_body or "/search?q=%EC%95%84%EB%A6%84%EB%8B%A4%EC%9A%B4%20%EC%95%84%EC%9D%B4&amp;field=title" not in family_rec_body:
        raise AssertionError("family recommendation should use the searchable Korean title for Wonder")
    if "클라라와 태양" in sf_rec_body or "천 개의 파랑" not in sf_rec_body:
        raise AssertionError("SF recommendation should not keep unavailable book-card targets")

    blog_post = assert_response(client, "/blog/soulib-guide")
    blog_post_body = blog_post.get_data(as_text=True)
    if "blog-body" not in blog_post_body or "blog-comment-form" not in blog_post_body:
        raise AssertionError("blog post page did not render expected markup")
    if "blog-post-cover" not in blog_post_body:
        raise AssertionError("blog post page did not render cover image")
    if "함께 읽기" not in blog_post_body or blog_post_body.find("blog-related") > blog_post_body.find("blog-comments"):
        raise AssertionError("blog post page should render related posts before comments")
    if "blog-figure-tall" not in blog_post_body or "/static/img/blog/soulib-guide/home-search.png" not in blog_post_body:
        raise AssertionError("blog post did not render guide screenshots")

    original_blog_get = blog_comments.requests.get
    original_blog_post = blog_comments.requests.post
    original_app_blog_get = app_search.get_blog_comments
    original_app_blog_create = app_search.create_blog_comment

    class FakeBlogCommentsResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return [
                {
                    "number": 301,
                    "title": "[블로그댓글] soulib-guide - 좋은 글입니다.",
                    "body": "## 이름\n테스터\n\n## 댓글 내용\n좋은 글입니다.",
                    "html_url": "https://github.com/pkkong/soulibrary/issues/301",
                    "created_at": "2026-05-14T08:17:00Z",
                }
            ]

    class FakeBlogCreateResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "number": 302,
                "title": "[블로그댓글] soulib-guide - 댓글 테스트입니다.",
                "body": "## 이름\n독자\n\n## 댓글 내용\n댓글 테스트입니다.",
                "html_url": "https://github.com/pkkong/soulibrary/issues/302",
                "created_at": "2026-05-14T08:18:00Z",
            }

    def fake_blog_get(url, headers=None, params=None, timeout=None):
        if not url.endswith("/issues"):
            raise AssertionError(f"unexpected blog comment list url: {url}")
        return FakeBlogCommentsResponse()

    def fake_blog_post(url, headers=None, json=None, timeout=None):
        if not url.endswith("/issues"):
            raise AssertionError(f"unexpected blog comment create url: {url}")
        if not json or "[블로그댓글] soulib-guide" not in json.get("title", ""):
            raise AssertionError(f"unexpected blog comment payload: {json}")
        # Comments become public issues: no browser or device details.
        body = json.get("body", "")
        if "User-Agent" in body or "SmokeBrowser" in body or not body.rstrip().endswith("댓글 테스트입니다."):
            raise AssertionError(f"blog comment issue should hold only post, name and comment: {body}")
        posted_bodies.append(body)
        return FakeBlogCreateResponse()

    posted_bodies = []
    original_comment_env = {
        "GITHUB_ISSUE_TOKEN": os.environ.get("GITHUB_ISSUE_TOKEN"),
        "GITHUB_ISSUE_REPO": os.environ.get("GITHUB_ISSUE_REPO"),
    }
    os.environ["GITHUB_ISSUE_TOKEN"] = "smoke-test-token"
    os.environ["GITHUB_ISSUE_REPO"] = "pkkong/soulibrary"
    blog_comments.requests.get = fake_blog_get
    blog_comments.requests.post = fake_blog_post
    app_search.get_blog_comments = blog_comments.get_blog_comments
    app_search.create_blog_comment = blog_comments.create_blog_comment
    try:
        blog_with_comments = assert_response(client, "/blog/soulib-guide")
        if "좋은 글입니다." not in blog_with_comments.get_data(as_text=True):
            raise AssertionError("blog comments did not render from GitHub issues")
        comment_submit = client.post(
            "/blog/soulib-guide",
            data={"author": "독자", "message": "댓글 테스트입니다.", "website": ""},
            headers={"User-Agent": "SmokeBrowser/1.0 (iPhone)"},
        )
        if comment_submit.status_code != 201 or "댓글을 등록했어요" not in comment_submit.get_data(as_text=True):
            raise AssertionError(f"blog comment submission failed: {comment_submit.status_code}")
        if len(posted_bodies) != 1:
            raise AssertionError("blog comment should create exactly one issue")
        if "이름과 댓글은 공개 GitHub 저장소에 올라가 누구나 볼 수 있어요." not in blog_with_comments.get_data(as_text=True):
            raise AssertionError("blog comment note should say only name and comment are public")
    finally:
        blog_comments.requests.get = original_blog_get
        blog_comments.requests.post = original_blog_post
        app_search.get_blog_comments = original_app_blog_get
        app_search.create_blog_comment = original_app_blog_create
        for name, value in original_comment_env.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value

    my_shelf = assert_response(client, "/my-shelf")
    if "shelf-shell" not in my_shelf.get_data(as_text=True):
        raise AssertionError("my shelf page did not render expected markup")

    share_response = client.post(
        "/api/shelves/share",
        json={
            "list": {"name": "스모크 서재"},
            "books": [
                {
                    "title": "프로젝트 헤일메리",
                    "author": "앤디 위어",
                    "publisher": "알에이치코리아",
                    "counts": {"kyobo": 1, "yes24": 0, "other": 1, "total": 2},
                }
            ],
        },
    )
    if share_response.status_code != 201:
        raise AssertionError(f"shared shelf creation failed: {share_response.status_code} {share_response.get_data(as_text=True)[:500]}")
    shared_payload = share_response.get_json()
    shared_page = assert_response(client, f"/shelf/{shared_payload['slug']}")
    if "shared-shelf-shell" not in shared_page.get_data(as_text=True):
        raise AssertionError("shared shelf page did not render expected markup")

    original_shared_storage = app_search.SHARED_SHELVES_STORAGE
    original_shared_env = {name: os.environ.get(name) for name in ("VERCEL", "K_SERVICE", "DATABASE_URL", "DB_HOST")}
    try:
        app_search.SHARED_SHELVES_STORAGE = "auto"
        os.environ["VERCEL"] = "1"
        os.environ.pop("DATABASE_URL", None)
        os.environ.pop("DB_HOST", None)
        try:
            app_search._shared_shelves_use_postgres()
        except RuntimeError as exc:
            if "Vercel shared shelves require" not in str(exc):
                raise
        else:
            raise AssertionError("Vercel shared shelves used JSON fallback without PostgreSQL env")
        os.environ.pop("VERCEL", None)
        os.environ["K_SERVICE"] = "soulib"
        try:
            app_search._shared_shelves_use_postgres()
        except RuntimeError as exc:
            if "shared shelves require" not in str(exc):
                raise
        else:
            raise AssertionError("Cloud Run shared shelves used JSON fallback without PostgreSQL env")
        os.environ.pop("K_SERVICE", None)
        os.environ["VERCEL"] = "1"

        os.environ["DATABASE_URL"] = "postgres://user:pass@example.supabase.co:5432/postgres"
        if not app_search._shared_shelves_use_postgres():
            raise AssertionError("shared shelves did not select PostgreSQL when DATABASE_URL was set")
    finally:
        app_search.SHARED_SHELVES_STORAGE = original_shared_storage
        for name, value in original_shared_env.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value

    if db_module.psycopg2 is not None:
        original_db_env = {name: os.environ.get(name) for name in ("DATABASE_URL", "DB_HOST")}
        original_connect = db_module.psycopg2.connect
        connect_calls = []

        class DummyPgConnection:
            def cursor(self, *args, **kwargs):
                raise AssertionError("smoke test should not execute SQL through dummy connection")

            def close(self):
                return None

        def fake_connect(*args, **kwargs):
            connect_calls.append((args, kwargs))
            return DummyPgConnection()

        try:
            os.environ["DATABASE_URL"] = "postgres://user:pass@example.supabase.co:6543/postgres?sslmode=require"
            os.environ.pop("DB_HOST", None)
            db_module.psycopg2.connect = fake_connect
            db_module.get_db().close()
        finally:
            db_module.psycopg2.connect = original_connect
            for name, value in original_db_env.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value
        if not connect_calls or connect_calls[0][0][0] != "postgres://user:pass@example.supabase.co:6543/postgres?sslmode=require":
            raise AssertionError("DATABASE_URL was not passed directly to psycopg2.connect")

    original_find_complete_live_book = live_search_routes._find_complete_live_book
    seo_live_calls = []

    def blocked_seo_live_lookup(*args, **kwargs):
        seo_live_calls.append((args, kwargs))
        raise AssertionError("SEO book pages must not block on live detail lookup")

    live_search_routes._find_complete_live_book = blocked_seo_live_lookup
    try:
        seo_page = assert_response(client, "/books/project-hail-mary")
        story_page = assert_response(client, "/books/1984").get_data(as_text=True)
    finally:
        live_search_routes._find_complete_live_book = original_find_complete_live_book
    if seo_live_calls:
        raise AssertionError("SEO book page called live detail lookup during server render")
    if "/api/live_book_detail?" not in seo_page.get_data(as_text=True):
        raise AssertionError("SEO book page did not include async detail hydration")
    story_description = re.search(r'<meta name="description" content="([^"]*)"', story_page)
    if not story_description or "&amp;#" in story_description.group(1) or "&#39;전쟁은 평화&#39;" not in story_description.group(1):
        raise AssertionError("book story description must escape quotes once, not show entity text")
    import blog_posts
    linked = blog_posts._inline("[그의 '말'](https://example.com/read?a=1&b=2)")
    if linked != '<a href="https://example.com/read?a=1&amp;b=2" target="_blank" rel="noopener"><span class="link-text">그의 &#x27;말&#x27;</span></a>':
        raise AssertionError(f"link text and address must be escaped once: {linked}")
    site_linked = blog_posts._inline("[27곳 비교](/libraries/gangnam)")
    if site_linked != '<a href="/libraries/gangnam"><span class="link-text">27곳 비교</span></a>':
        raise AssertionError(f"same-site blog links must open in the same tab: {site_linked}")
    if blog_posts._inline("[x](//evil.example/a)") != "x":
        raise AssertionError("protocol-relative links must not render as site links")

    catalog_tmp = ROOT_DIR / "web" / "data" / "_tmp_smoke_catalog.json"
    catalog_tmp.write_text(json.dumps({
        "version": 1,
        "generated_at": "2026-12-03",
        "books": [
            {
                "title": "프로젝트 헤일메리", "author": "앤디 위어", "publisher": "알에이치코리아(RHK)",
                "image_url": "https://image.example.com/hail.jpg", "library_count": 2,
                "libraries": [
                    {"code": "gangnam", "short": "강남", "service_type": "Owned", "provider": "교보문고"},
                    {"code": "gangdong_owned", "short": "강동", "service_type": "Owned", "provider": "YES24"},
                    {"code": "gangdong_subs", "short": "강동", "service_type": "Subscription", "provider": "교보문고"},
                    {"code": "gangnam", "short": "강남", "service_type": "Owned", "provider": "교보문고"},
                ],
                "checked_at": "2026-12-03",
            },
            {
                "title": "스모크 카탈로그 전용 책", "author": "테스터", "publisher": "테스트",
                "image_url": "https://image.example.com/smoke.jpg", "library_count": 2,
                "libraries": [
                    {"code": "gangnam", "short": "강남", "service_type": "Owned", "provider": "교보문고"},
                    {"code": "mapo", "short": "마포", "service_type": "Owned", "provider": "교보문고"},
                ],
                "checked_at": "2026-12-03",
            },
        ],
    }, ensure_ascii=False), encoding="utf-8")
    previous_catalog = os.environ.get("SEO_BOOKS_CATALOG_PATH")
    os.environ["SEO_BOOKS_CATALOG_PATH"] = str(catalog_tmp)
    try:
        snap_page = assert_response(client, "/books/project-hail-mary").get_data(as_text=True)
        for marker in ('property="og:image"', "BreadcrumbList", "서울 전자도서관 3곳 소장"):
            if marker not in snap_page:
                raise AssertionError(f"SEO book page with snapshot missing {marker}")
        # Stored library_count stays 2 (districts); display counts distinct codes like the live search.
        hail_snapshot = next(b for b in seo_books.get_seo_books() if b["slug"] == "project-hail-mary")["snapshot"]
        if hail_snapshot["library_count"] != 2 or hail_snapshot["holding_count"] != 3:
            raise AssertionError(f"SEO snapshot counts wrong: {hail_snapshot['library_count']}/{hail_snapshot['holding_count']}")
        bare_view = app_search._snapshot_view({"snapshot": seo_books._snapshot_from_catalog({"library_count": 2, "libraries": []})})
        if bare_view["count"] != 2 or bare_view["places"] != []:
            raise AssertionError(f"Snapshot view without guide rows should keep count: {bare_view}")
        guide_block = snap_page.split('id="book-guide-links-title"', 1)[-1].split("</section>", 1)[0]
        if guide_block.count('href="/libraries/gangdong"') != 1 or guide_block.count('href="/libraries/gangnam"') != 1:
            raise AssertionError("SEO book guide links should stay one per district")
        books_index = assert_response(client, "/books").get_data(as_text=True)
        if "인기 전자책 2권" not in books_index or "앤디 위어 · 3곳 소장" not in books_index:
            raise AssertionError("/books should list catalog books with distinct-code holding counts")
        if books_index.index("프로젝트 헤일메리") > books_index.index("스모크 카탈로그 전용 책"):
            raise AssertionError("/books should sort by distinct-code holding count")
        for clutter in ("전자책으로 빌려 읽는 법", 'class="seo-book-places"', "seo-book-breadcrumb"):
            if clutter in snap_page:
                raise AssertionError(f"SEO book page should not render boilerplate block {clutter}")
        story_path = ROOT_DIR / "content" / "books" / "스모크-카탈로그-전용-책.md"
        story_path.write_text(
            "---\ntitle: 스모크 카탈로그 전용 책\nupdated: 2026-12-03\n---\n\n"
            "첫 문단은 [기사 문구](https://example.com/a)에 링크를 건다.\n\n둘째 문단은 **굵게** 쓴다.\n",
            encoding="utf-8",
        )
        try:
            catalog_only = assert_response(client, "/books/스모크-카탈로그-전용-책").get_data(as_text=True)
        finally:
            story_path.unlink(missing_ok=True)
        for marker in ('class="book-story-body"', 'href="https://example.com/a"', "<strong>굵게</strong>",
                       '<meta name="description" content="첫 문단은 기사 문구에 링크를 건다.'):
            if marker not in catalog_only:
                raise AssertionError(f"book story did not render: {marker}")
        from urllib.parse import quote as _quote
        from werkzeug.test import EnvironBuilder as _EnvironBuilder

        for raw_path in ("/books/" + _quote("스모크-카탈로그-전용-책"), "/books/스모크-카탈로그-전용-책"):
            environ = _EnvironBuilder(path="/").get_environ()
            environ["PATH_INFO"] = raw_path
            captured = {}

            def _start_response(status, headers, exc_info=None):
                captured["status"] = status

            body = b"".join(app.wsgi_app(environ, _start_response)).decode("utf-8", "replace")
            if not captured.get("status", "").startswith("200") or "서울 전자도서관 2곳 소장" not in body:
                raise AssertionError(f"Korean SEO book slug failed for runtime PATH_INFO form {raw_path!r}")
            if "이 책이 있는 전자도서관 이용 방법" not in body or 'href="/libraries/' not in body:
                raise AssertionError("SEO book page should link the guides of libraries holding it")
        guide_with_books = assert_response(client, "/libraries/gangnam").get_data(as_text=True)
        if "/books/project-hail-mary" not in guide_with_books:
            raise AssertionError("library guide page did not list books held there")
    finally:
        if previous_catalog is None:
            os.environ.pop("SEO_BOOKS_CATALOG_PATH", None)
        else:
            os.environ["SEO_BOOKS_CATALOG_PATH"] = previous_catalog
        catalog_tmp.unlink(missing_ok=True)

    original_seo_env = {
        "SEO_AUTO_CAPTURE": os.environ.get("SEO_AUTO_CAPTURE"),
        "SEO_DYNAMIC_BOOKS": os.environ.get("SEO_DYNAMIC_BOOKS"),
        "SEO_AUTO_PUBLISH": os.environ.get("SEO_AUTO_PUBLISH"),
        "SEO_BOOKS_PATH": os.environ.get("SEO_BOOKS_PATH"),
    }
    seo_tmp = ROOT_DIR / "data" / "_tmp_smoke_seo_books.json"
    seo_tmp.unlink(missing_ok=True)
    for env_name in ("SEO_AUTO_CAPTURE", "SEO_DYNAMIC_BOOKS", "SEO_AUTO_PUBLISH"):
        os.environ.pop(env_name, None)
    os.environ["SEO_BOOKS_PATH"] = str(seo_tmp)
    try:
        recorded = seo_books.record_search_results(
            "자동 SEO 테스트",
            {
                "items": [
                    {
                        "title": "자동 SEO 테스트",
                        "author": "테스터",
                        "publisher": "테스트출판",
                        "counts": {"total": 99},
                    }
                ]
            },
        )
        if recorded != 0 or seo_tmp.exists():
            raise AssertionError("SEO auto capture should be disabled by default")

        os.environ["SEO_AUTO_CAPTURE"] = "1"
        os.environ.pop("SEO_AUTO_PUBLISH", None)
        recorded = seo_books.record_search_results(
            "자동 SEO 테스트",
            {
                "items": [
                    {
                        "title": "자동 SEO 테스트",
                        "author": "테스터",
                        "publisher": "테스트출판",
                        "counts": {"total": 99},
                    }
                ]
            },
        )
        if recorded != 1:
            raise AssertionError("SEO explicit capture did not store candidate")
        os.environ["SEO_AUTO_PUBLISH"] = "1"
        recorded_again = seo_books.record_search_results(
            "자동 SEO 테스트",
            {
                "items": [
                    {
                        "title": "자동 SEO 테스트",
                        "author": "테스터",
                        "publisher": "테스트출판",
                        "counts": {"total": 99},
                    }
                ]
            },
        )
        if recorded_again != 1:
            raise AssertionError("SEO repeated capture did not update existing candidate")
        with seo_tmp.open(encoding="utf-8") as f:
            seo_store = json.load(f)
        captured_book = next(book for book in seo_store["books"] if book["title"] == "자동 SEO 테스트")
        if captured_book.get("status") != "candidate":
            raise AssertionError("SEO search capture should never publish candidates directly")
        if any(book.get("slug") == "자동-seo-테스트" for book in seo_books.get_seo_books()):
            raise AssertionError("SEO captured candidates should not publish by default")

        def matching_seo_search(query, field, providers_raw, libraries_raw, limit, offset):
            if query != "자동 SEO 테스트" or field != "title":
                raise AssertionError(f"unexpected SEO validation query: {query}/{field}")
            return {
                "items": [
                    {
                        "title": "자동 SEO 테스트",
                        "author": "테스터",
                        "publisher": "테스트출판",
                        "counts": {"total": 12},
                        "image_url": "https://example.com/cover.jpg",
                        "live_detail_key": "smoke-seo-key",
                    }
                ]
            }

        review_summary = seo_books.review_seo_candidates(matching_seo_search, auto_publish=False)
        if review_summary.get("approved") != 1:
            raise AssertionError(f"SEO validation did not approve matching candidate: {review_summary}")
        with seo_tmp.open(encoding="utf-8") as f:
            seo_store = json.load(f)
        approved_book = next(book for book in seo_store["books"] if book["title"] == "자동 SEO 테스트")
        if approved_book.get("status") != "approved" or approved_book.get("validation", {}).get("score", 0) < 70:
            raise AssertionError("SEO validation did not store approved review metadata")
        os.environ["SEO_DYNAMIC_BOOKS"] = "1"
        if any(book.get("slug") == "자동-seo-테스트" for book in seo_books.get_seo_books()):
            raise AssertionError("SEO approved candidates should not render as published pages")

        publish_summary = seo_books.review_seo_candidates(matching_seo_search, auto_publish=True)
        if publish_summary.get("published") != 1:
            raise AssertionError(f"SEO validation did not publish matching candidate: {publish_summary}")
        if not any(book.get("slug") == "자동-seo-테스트" for book in seo_books.get_seo_books()):
            raise AssertionError("SEO published dynamic book did not render when enabled")

        os.environ.pop("SEO_AUTO_PUBLISH", None)
        recorded_bad = seo_books.record_search_results(
            "검증 실패 테스트",
            {
                "items": [
                    {
                        "title": "검증 실패 테스트",
                        "author": "다른저자",
                        "publisher": "다른출판",
                        "counts": {"total": 99},
                    }
                ]
            },
        )
        if recorded_bad != 1:
            raise AssertionError("SEO bad candidate fixture was not captured")

        def mismatched_seo_search(query, field, providers_raw, libraries_raw, limit, offset):
            return {
                "items": [
                    {
                        "title": "완전히 다른 책",
                        "author": "불일치",
                        "publisher": "불일치",
                        "counts": {"total": 1},
                    }
                ]
            }

        reject_summary = seo_books.review_seo_candidates(mismatched_seo_search, auto_publish=True)
        if reject_summary.get("rejected") != 1:
            raise AssertionError(f"SEO validation did not reject mismatched candidate: {reject_summary}")
        with seo_tmp.open(encoding="utf-8") as f:
            seo_store = json.load(f)
        rejected_book = next(book for book in seo_store["books"] if book["title"] == "검증 실패 테스트")
        if rejected_book.get("status") != "rejected":
            raise AssertionError("SEO mismatched candidate was not marked rejected")
    finally:
        seo_tmp.unlink(missing_ok=True)
        for name, value in original_seo_env.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value

    empty_search = assert_response(client, "/api/search")
    if empty_search.headers.get("X-Robots-Tag") != "noindex, nofollow":
        raise AssertionError("API responses must send X-Robots-Tag noindex,nofollow")
    payload = empty_search.get_json()
    if payload != {"total": 0, "items": []}:
        raise AssertionError(f"unexpected empty search payload: {payload}")

    sitemap = assert_response(client, "/sitemap.xml")
    sitemap_body = sitemap.get_data(as_text=True)
    if "/sitemap-static.xml" not in sitemap_body:
        raise AssertionError("sitemap index did not include static sitemap")

    seo_landing_paths = (
        "/ebook-search",
        "/digital-library-search",
        "/seoul-ebook-library-search",
    )
    for path in seo_landing_paths:
        page = assert_response(client, path)
        body = page.get_data(as_text=True)
        if f'href="http://localhost{path}"' not in body and f'href="https://www.soulib.kr{path}"' not in body:
            raise AssertionError(f"{path} did not render canonical link")
        if '<meta name="description"' not in body:
            raise AssertionError(f"{path} did not render meta description")
        if 'class="landing-search seo-landing-search"' not in body or 'action="/search"' not in body or 'name="q"' not in body:
            raise AssertionError(f"{path} did not render search form")

    seoul_ebook = assert_response(client, "/seoul-ebook-library-search").get_data(as_text=True)
    if "<title>서울 전자책 무료로 빌려 보기 - 서울 전자도서관 27곳 한 번에 검색</title>" not in seoul_ebook:
        raise AssertionError("/seoul-ebook-library-search title should lead with 서울 전자책")
    if "서울 전자책은 서울도서관, 서울시교육청, 25개 구 전자도서관에서 무료로 빌릴 수 있습니다." not in seoul_ebook:
        raise AssertionError("/seoul-ebook-library-search description should name the 27 libraries")
    import library_guides as guides_module
    if len(guides_module.get_library_guides()) != 27 or sum(
        1 for guide in guides_module.get_library_guides() if guide["key"] not in {"seoul", "sen"}
    ) != 25:
        raise AssertionError("/seoul-ebook-library-search says 27곳 (서울도서관, 교육청, 25개 구): guide count changed")

    static_sitemap = assert_response(client, "/sitemap-static.xml")
    static_sitemap_body = static_sitemap.get_data(as_text=True)
    for path in seo_landing_paths:
        if path not in static_sitemap_body:
            raise AssertionError(f"static sitemap did not include {path}")
    if "/more" in static_sitemap_body:
        raise AssertionError("static sitemap should not include /more (noindex)")
    if "/reports" in static_sitemap_body:
        raise AssertionError("static sitemap should not include /reports")
    if "/search<" in static_sitemap_body:
        raise AssertionError("static sitemap should not list the noindex /search page")
    for path in ("/libraries", "/libraries/gangnam", "/libraries/sen", "/books"):
        if path not in static_sitemap_body:
            raise AssertionError(f"static sitemap did not include {path}")
    # lastmod is each page's own change day (seo-win-plan 12-17), not today for every URL.
    if "<changefreq>" in static_sitemap_body:
        raise AssertionError("static sitemap should not claim a change frequency")
    static_lastmods = dict(re.findall(r"<loc>https?://[^/<]+(/[^<]*)</loc><lastmod>([^<]+)</lastmod>", static_sitemap_body))
    from blog_posts import get_blog_posts as _sitemap_posts
    for post in _sitemap_posts()[:5]:
        if static_lastmods.get(f"/blog/{post['slug']}") != post["date"][:10]:
            raise AssertionError(f"blog post lastmod should be its date: {post['slug']}")
    if static_lastmods.get("/ebook-search") != "2026-12-12" or len(set(static_lastmods.values())) < 3:
        raise AssertionError(f"static sitemap lastmod should follow each page's change day: {sorted(set(static_lastmods.values()))[:5]}")
    if "/sitemap-ebooks.xml" not in sitemap_body:
        raise AssertionError("sitemap index did not include the e-book page sitemap")
    ebooks_sitemap = assert_response(client, "/sitemap-ebooks.xml").get_data(as_text=True)
    if "/books/project-hail-mary" not in ebooks_sitemap:
        raise AssertionError("e-book sitemap did not include static SEO book pages")

    guides_index = assert_response(client, "/libraries").get_data(as_text=True)
    if guides_index.count('href="/libraries/') < 27:
        raise AssertionError("library guide index should link all 25 districts plus Seoul Library and SEN")
    for marker in ("대출 권수·기간 비교", 'class="guide-compare-list"', "앱별로 보기", "서울 전자도서관 비교", "많이 빌리는 순", "가나다순"):
        if marker not in guides_index:
            raise AssertionError(f"library guide index missing comparison marker {marker}")
    # Search title/description: the numbers are the table's own (official notices).
    import library_guides as guides_module
    index_title = re.search(r"<title>(.*?)</title>", guides_index, re.S).group(1).strip()
    index_desc = html.unescape(re.search(r'<meta name="description" content="([^"]*)"', guides_index).group(1))
    if index_title != "서울 도서관 전자책 대출 27곳 비교 - 권수·기간·가입 방법 | Soulib":
        raise AssertionError(f"/libraries title changed: {index_title}")
    for key, label in (("seoul", "서울도서관"), ("sen", "서울시교육청"), ("gangnam", "강남구")):
        facts = guides_module.loan_summary(guides_module.get_library_guide(key)["loan_limit"])
        if f"{label} {facts['count']}·{facts['days']}" not in index_desc:
            raise AssertionError(f"/libraries description should carry {label}'s notice numbers: {index_desc}")
    if "가입 자격을 한 표로" in index_desc:
        raise AssertionError("the comparison table has no eligibility column")
    guide_page = assert_response(client, "/libraries/gangnam").get_data(as_text=True)
    for marker in ('name="libraries" value="gangnam"', "ebook.gangnam.go.kr", "BreadcrumbList", "다른 지역 전자도서관"):
        if marker not in guide_page:
            raise AssertionError(f"library guide page missing {marker}")
    assert_response(client, "/libraries/not-a-district", expected_status=404)
    # Bookers subscription buttons open the login page with the library filled in.
    for key, code in (("gwangjin", "0000000819"), ("gangbuk", "0000000737")):
        page = assert_response(client, f"/libraries/{key}").get_data(as_text=True)
        if f"login.do?requestOrgName=" not in page or f"requestCode={code}" not in page or 'href="https://www.bookers.life/login.do"' in page:
            raise AssertionError(f"/libraries/{key} 구독형 button should carry the Bookers library name and code {code}")
    gwangjin_page = assert_response(client, "/libraries/gwangjin").get_data(as_text=True)
    # Bottom official links say what each page is (QA r3).
    if ">대출 정책<" not in assert_response(client, "/libraries/seocho").get_data(as_text=True):
        raise AssertionError("/libraries/seocho official links should be named ('대출 정책')")
    # Compare list second line: one way of saying 'not known'.
    compare_index = assert_response(client, "/libraries").get_data(as_text=True)
    subs = [re.sub(r"<[^>]+>", "", sub) for sub in re.findall(r'<span class="guide-compare-sub">(.*?)</span></a>', compare_index, re.S)]
    if len(subs) != 27 or any(not (sub == "연장·읽는 앱 안내 확인" or re.match(r"연장 (\d+회|가능|불가|안내 확인) · .+", sub)) for sub in subs):
        raise AssertionError(f"/libraries compare second lines should read '연장 … · 앱' or '연장·읽는 앱 안내 확인': {subs}")
    if "12월 3일 공식 안내 기준이에요. 구독형 전자책은 12월 15일에 확인했어요." not in gwangjin_page:
        raise AssertionError("광진 guide should date the rechecked subscription line apart from the rest")
    if "구독형 전자책은" in assert_response(client, "/libraries/gangbuk").get_data(as_text=True).split("공식 안내 기준이에요")[1][:40]:
        raise AssertionError("only guides with a later subscription check show the second date")

    # Guide pages (design ③): summary card (numbers, app, who), one ink button, steps with the
    # search box, books, the full rules. Every official link stays; only 교육청's duplicate goes.
    # Internal config labels and boilerplate never reach readers.
    import library_guides as guides_module
    all_guides = guides_module.get_library_guides()
    if len(all_guides) != 27:
        raise AssertionError(f"expected 27 library guides, got {len(all_guides)}")
    for item in all_guides:
        body = assert_response(client, f"/libraries/{item['key']}").get_data(as_text=True)
        visible = re.sub(r"<script.*?</script>|<head>.*?</head>", "", body, flags=re.S)
        if "솔잎" in body:
            raise AssertionError(f"/libraries/{item['key']} should name the service Soulib")
        for leaked in ("자체 플랫폼", "여러 공급사", "정리했어요", "보통 도서관 홈페이지 회원으로"):
            if leaked in visible:
                raise AssertionError(f"/libraries/{item['key']} shows internal or boilerplate text {leaked!r}")
        if visible.count("<h1") != 1 or f'<h1 id="guide-title">{item["title_name"]}</h1>' not in visible:
            raise AssertionError(f"/libraries/{item['key']} should have exactly one h1 naming the e-library")
        apps_block = re.search(r'<dt>읽는 앱</dt><dd class="guide-apps-value">(.*?)</dd>', visible, re.S)
        # One store name per app (교보문고 전자도서관, 예스24 전자도서관, 웅진북센 EBOOK).
        if item["apps"] and (not apps_block or re.sub(r"<[^>]+>", "", apps_block.group(1)).strip() != ", ".join(item["screen_apps"])):
            raise AssertionError(f"/libraries/{item['key']} reader apps should list app names only")
        for marker in ('action="/search"', f'name="libraries" value="{",".join(item["codes"])}"', 'name="q"', 'placeholder="책 제목이나 저자"'):
            if marker not in body:
                raise AssertionError(f"/libraries/{item['key']} search form missing {marker}")
        for row in item["collections"]:
            if f'href="{html.escape(row["homepage_url"], quote=True)}"' not in body:
                raise AssertionError(f"/libraries/{item['key']} lost official link {row['homepage_url']}")
        main_label = f'{item["area"]} 전자책 열기' if item["area"].endswith("도서관") else f'{item["title_name"]} 열기'
        if body.count('class="guide-primary"') != 1 or f'>{main_label}<' not in body:
            raise AssertionError(f"/libraries/{item['key']} should have one main button '{item['title_name']} 열기'")
        if any(row["subscription"] and row["homepage_url"] != item["collections"][0]["homepage_url"] for row in item["collections"]) and "구독형 전자책 열기" not in body:
            raise AssertionError(f"/libraries/{item['key']} lost its 구독형 link")
        if "–" in visible.split('id="guide-books-title"')[0]:
            raise AssertionError(f"/libraries/{item['key']} summary should say '공식 안내 확인', never '–'")
        order = [body.find("이용 대상"), body.find('class="guide-primary"'), body.find('class="guide-search"')]
        if item["signup"]:
            order.insert(2, body.find('id="guide-signup-title"'))
        if -1 in order or order != sorted(order):
            raise AssertionError(f"/libraries/{item['key']} should show who, the button, sign-up, then search: {sorted(order)}")
        if not item["eligibility"] and "공식 안내 확인" not in body:
            raise AssertionError(f"/libraries/{item['key']} without research should point to the official site")
        for app_group in guides_module.guides_by_app([item]):
            if not item["apps"]:
                raise AssertionError(f"{item['key']} joined app group {app_group['label']} without a confirmed app")
    for key, facts in {
        "eunpyeong": ("도서대출 회원", "PC에서 은평구립전자도서관에 로그인", "10권, 7일", "PC에서만", "리브로피아"),
        "sen": ("정회원", "재외동포", "외국인등록자", "서울 주민등록자만", "처음 한 번 로그인", "소장형 전자책은 1인 10권, 7일", "월 5권, 14일", "부커스"),
    }.items():
        body = assert_response(client, f"/libraries/{key}").get_data(as_text=True)
        for fact in facts:
            if fact not in body:
                raise AssertionError(f"/libraries/{key} lost researched fact {fact!r}")
    for key in ("seongdong", "geumcheon"):
        body = assert_response(client, f"/libraries/{key}").get_data(as_text=True)
        if 'id="guide-signup-title"' in body or 'id="guide-loan-title"' in body:
            raise AssertionError(f"/libraries/{key} has no research and should not render empty rule sections")
    index_visible = re.sub(r"<script.*?</script>|<head>.*?</head>", "", guides_index, flags=re.S)
    for leaked in ("자체 플랫폼", "여러 공급사"):
        if leaked in index_visible:
            raise AssertionError(f"/libraries shows internal label {leaked!r}")
    if not (0 <= guides_index.find('id="guide-list-title"') < guides_index.find('id="guide-compare-title"') < guides_index.find('id="guide-apps-title" class="guide-section-title">앱별로 보기')):
        raise AssertionError("/libraries should show the district grid before the comparison list and app groups")
    region_list = guides_index[guides_index.find('id="guide-list-title"'):guides_index.find('id="guide-compare-title"')]
    grid_links = re.findall(r'<a href="/libraries/([a-z]+)">([^<]+)</a>', region_list)
    if len(grid_links) != 27 or [key for key, _ in grid_links[-2:]] != ["seoul", "sen"] or grid_links[0][1] != "강남":
        raise AssertionError(f"/libraries grid should be the home grid: 25 districts 가나다순, then 서울도서관·교육청: {grid_links[:2]}")
    compare_list = guides_index.split('data-guide-compare>', 1)[1].split("</ol>", 1)[0]
    compare_keys = re.findall(r'href="/libraries/([a-z]+)"', compare_list)
    if len(compare_keys) != 27 or compare_keys[0] != "seoul" or "–" in compare_list or "안내 확인" not in compare_list:
        raise AssertionError(f"/libraries list should start in 많이 빌리는 순 with '안내 확인' for missing numbers: {compare_keys[:3]}")
    if len(set(re.findall(r'href="/libraries/([a-z]+)"', guides_index))) != 27:
        raise AssertionError("/libraries should link all 27 guides")
    if guides_index.count("<h1") != 1 or '<h1 id="guide-title">서울 전자도서관 비교와 이용 방법</h1>' not in guides_index:
        raise AssertionError("/libraries h1 is the search wording and stays")

    # Search snippets: no internal platform labels, specific copy for 은평·교육청,
    # and pages that already name a real supplier keep the generic copy.
    def _guide_meta(path):
        html = assert_response(client, path).get_data(as_text=True)
        title = re.search(r"<title>(.*?)</title>", html, re.S)
        desc = re.search(r'<meta name="description" content="([^"]*)"', html)
        if not title or not desc:
            raise AssertionError(f"{path} missing <title> or meta description")
        return title.group(1).strip(), desc.group(1)

    guide_research = {
        row["key"]: row
        for row in json.loads((ROOT_DIR / "web" / "data" / "library_guides_research.json").read_text(encoding="utf-8"))["libraries"]
    }
    for key in ("eunpyeong", "sen", "gangnam", "seoul", "yeongdeungpo"):
        title, desc = _guide_meta(f"/libraries/{key}")
        for label in ("자체 플랫폼", "여러 공급사"):
            if label in title or label in desc:
                raise AssertionError(f"/libraries/{key} meta leaked internal label {label}")
    expected_meta = {
        "eunpyeong": (("리브로피아", "10권·7일", "| Soulib"), ("리브로피아", "10권·7일", "PC에서 은평구립전자도서관에 로그인")),
        "sen": (("책 검색·이용방법", "소장형 10권·7일", "정회원 가입", "| Soulib"), ("서울에 살거나 서울에서 일하거나 학교에 다니면", "통합도서관", "정회원", "소장형 전자책은 1인 10권, 7일, 1회 연장", "구독형은 부커스 앱에서 따로")),
        # Matches the searches "서울도서관 전자책 (이용 방법)", "서울도서관 정회원".
        "seoul": (("서울도서관 전자책 이용방법", "정회원 가입", "소장형 20권(오디오북 포함)·15일", "| Soulib"), ("서울도서관 정회원", "전자책", "비대면 자격확인", "1인 20권, 15일, 1회 7일 연장", "대출 수 제한 없이")),
    }
    for key, (title_markers, desc_markers) in expected_meta.items():
        title, desc = _guide_meta(f"/libraries/{key}")
        if "지금 빌릴 수 있는" in desc:
            raise AssertionError(f"/libraries/{key} description should not promise current availability")
        for marker in title_markers:
            if marker not in title:
                raise AssertionError(f"/libraries/{key} title missing {marker}: {title}")
        for marker in desc_markers:
            if marker not in desc:
                raise AssertionError(f"/libraries/{key} description missing {marker}: {desc}")
    sen_title, sen_desc = _guide_meta("/libraries/sen")
    # 부커스 구독형 has its own monthly limit: SEN numbers only ever stand next to "소장형".
    if re.search(r"(?<!\d)(?<!소장형 )\d+권", sen_title) or re.search(r"(?<!\d)(?<!1인 )\d+권", sen_desc):
        raise AssertionError(f"SEN loan numbers must be labelled 소장형: {sen_title} / {sen_desc}")
    # Hand-written facts must still match the research file.
    eunpyeong_row, sen_row = guide_research["eunpyeong"], guide_research["sen"]
    if (
        "리브로피아" not in eunpyeong_row["apps"]
        or "10권, 7일" not in (eunpyeong_row["loan_limit"] or "")
        or "PC에서 은평구립전자도서관에 로그인" not in (eunpyeong_row["signup"] or "")
    ):
        raise AssertionError("eunpyeong meta override no longer matches library_guides_research.json")
    if (
        "부커스" not in sen_row["apps"]
        or "구독형" not in (sen_row["subscription"] or "")
        or "서울 소재 직장·학교" not in (sen_row["eligibility"] or "")
        or "소장형 전자책은 1인 10권, 7일" not in (sen_row["loan_limit"] or "")
        or "한 번 연장" not in (sen_row["loan_limit"] or "")
    ):
        raise AssertionError("sen meta override no longer matches library_guides_research.json")
    # The four district overrides of 12-21: every rule they state is still in the research row,
    # and the page really has the book search they promise.
    for key, facts in {
        "dongdaemun": (("eligibility", "정회원만"), ("loan_limit", "1인 최대 5권, 7일(1회 7일 연장 가능)")),
        "yangcheon": (("eligibility", "회원카드"), ("subscription", "월 5권(매월 초기화), 14일")),
        "gangdong": (("eligibility", "정회원"), ("subscription", "월 8권, 15일")),
        "mapo": (("eligibility", "회원증 소지자(정회원)"), ("signup", "방문해 회원증 발급"), ("signup", "서울온 앱으로 모바일 회원증")),
    }.items():
        for field, fact in facts:
            if fact not in (guide_research[key][field] or ""):
                raise AssertionError(f"{key} meta override no longer matches library_guides_research.json: {fact}")
    if guide_research["mapo"]["loan_limit"]:
        raise AssertionError("mapo now has a loan rule: put it in the meta override")
    for key in ("eunpyeong", "dongdaemun", "yangcheon", "sen", "gangdong", "mapo"):
        title, desc = _guide_meta(f"/libraries/{key}")
        if "전자도서관 책 검색·이용방법 - " not in title or "제목이나 저자로 찾을 수 있습니다" not in desc:
            raise AssertionError(f"/libraries/{key} meta should name the book search: {title}")
        if 'class="guide-search" action="/search"' not in client.get(f"/libraries/{key}").get_data(as_text=True):
            raise AssertionError(f"/libraries/{key} meta promises a book search the page does not have")
    seoul_row = guide_research["seoul"]
    if (
        "서울 소재 직장·학교" not in (seoul_row["eligibility"] or "")
        or "비대면 자격확인" not in (seoul_row["signup"] or "")
        or "국내 전자책·오디오북 통합 1인 20권(예약 5권 포함), 15일, 1회 7일 연장" not in (seoul_row["loan_limit"] or "")
        or "대출 수 제한 없이" not in (seoul_row["subscription"] or "")
    ):
        raise AssertionError("seoul meta override no longer matches library_guides_research.json")
    # One template for every district (title-fix-8, 3-5): numbers only from the notice.
    for guide in guides_module.get_library_guides():
        title, desc = _guide_meta(f"/libraries/{guide['key']}")
        title, desc = html.unescape(title), html.unescape(desc)
        if "지금 빌릴 수 있는" in desc:
            raise AssertionError(f"/libraries/{guide['key']} description should not promise current availability")
        if guide["key"] in {"eunpyeong", "sen", "seoul"}:
            continue
        facts = guides_module.loan_summary(guide["loan_limit"])
        numbers = re.search(r"(대출|소장형) (\d+권)·(\d+일)", title)
        if numbers and (numbers.group(2), numbers.group(3)) != (facts["count"], facts["days"]):
            raise AssertionError(f"/libraries/{guide['key']} title numbers differ from the notice: {title}")
        # 구독형 has its own limit: where it runs, the numbers say 소장형.
        offers_subscription = bool(guide["has_subscription"] or (guide["subscription_note"] or "").strip())
        if numbers and numbers.group(1) != ("소장형" if offers_subscription else "대출"):
            raise AssertionError(f"/libraries/{guide['key']} title should label the numbers {'소장형' if offers_subscription else '대출'}: {title}")
        if not numbers and facts["count"] and facts["days"] and "임시" not in guide["loan_limit"]:
            raise AssertionError(f"/libraries/{guide['key']} title should carry the notice numbers: {title}")
        if guide["loan_limit"] and guide["loan_limit"].split(".")[0] not in desc:
            raise AssertionError(f"/libraries/{guide['key']} description should quote the loan rule: {desc}")
    expected_titles = {
        "yangcheon": "양천구 전자도서관 책 검색·이용방법 - 소장형 3권·14일, 교보문고·북큐브 앱 | Soulib",
        "gwangjin": "광진구 전자도서관 이용방법 - 소장형 7권·15일, 교보문고·부커스 앱 | Soulib",
        "junggu": "서울 중구 전자도서관 이용방법 - 대출 5권·14일, 교보문고 앱 | Soulib",
        "dongdaemun": "동대문구 전자도서관 책 검색·이용방법 - 대출 5권·7일, 교보문고·YES24 앱 | Soulib",
        "yeongdeungpo": "영등포구 전자도서관 이용방법 - 소장형 3권·5일, 교보문고·YES24 앱 | Soulib",
        # Temporary limit (3권, 임시 7권): no number in the title.
        "seodaemun": "서대문구 전자도서관 이용방법 - 회원가입, 대출 권수, 전자책 앱 | Soulib",
    }
    for key, expected in expected_titles.items():
        title, _ = _guide_meta(f"/libraries/{key}")
        if html.unescape(title) != expected:
            raise AssertionError(f"/libraries/{key} title: {title}")
    _, sd_desc = _guide_meta("/libraries/seongdong")
    if "회원가입과 이용 자격" in sd_desc:
        raise AssertionError("a guide without researched rules should not claim to explain them")

    # Search detail pages for books that have a /books page point search engines there,
    # and must still render normally if that lookup fails.
    detail_with_page = assert_response(client, "/live_book?title=" + quote("프로젝트 헤일메리") + "&author=" + quote("앤디 위어")).get_data(as_text=True)
    if 'rel="canonical" href="http://localhost/books/project-hail-mary"' not in detail_with_page:
        raise AssertionError("search detail page should declare the /books page as canonical")
    detail_without_page = assert_response(client, "/live_book?title=" + quote("존재하지 않는 테스트 책")).get_data(as_text=True)
    if 'rel="canonical"' in detail_without_page:
        raise AssertionError("search detail page without a /books page should not declare a canonical")
    import seo_books as _seo_books_module

    _original_find = _seo_books_module.find_seo_book
    _seo_books_module.find_seo_book = lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("boom"))
    try:
        assert_response(client, "/live_book?title=" + quote("프로젝트 헤일메리"))
        blog_ok = assert_response(client, "/blog/sf-ebook-starter-recommendations").get_data(as_text=True)
        if "blog-search-card" not in blog_ok:
            raise AssertionError("blog cards must still render when the book-page lookup fails")
    finally:
        _seo_books_module.find_seo_book = _original_find

    books_index = assert_response(client, "/books").get_data(as_text=True)
    if "무료로 빌려 읽는 인기 전자책" not in books_index:
        raise AssertionError("/books index did not render")

    rss = assert_response(client, "/blog/rss.xml")
    rss_body = rss.get_data(as_text=True)
    if "application/rss+xml" not in rss.headers.get("Content-Type", "") or "<item>" not in rss_body:
        raise AssertionError("blog RSS feed did not render items")
    if 'type="application/rss+xml"' not in assert_response(client, "/blog").get_data(as_text=True):
        raise AssertionError("pages should advertise the blog RSS feed")

    indexnow = assert_response(client, f"/{app_search.INDEXNOW_KEY}.txt")
    if indexnow.get_data(as_text=True).strip() != app_search.INDEXNOW_KEY:
        raise AssertionError("IndexNow key file did not return the key")

    legacy_book = assert_response(client, "/book/1", expected_status=301)
    if not legacy_book.headers.get("Location", "").endswith("/search"):
        raise AssertionError(f"legacy book detail did not redirect to search: {legacy_book.headers.get('Location')}")

    legacy_libraries = assert_response(client, "/api/book_libraries?book_id=1", expected_status=404)
    legacy_payload = legacy_libraries.get_json()
    if legacy_payload.get("error") != "legacy_detail_unavailable":
        raise AssertionError(f"unexpected legacy libraries payload: {legacy_payload}")

    utc_created_at = datetime(2026, 5, 14, 8, 17, tzinfo=timezone.utc)
    decorated_report = report_routes._issue_to_report(
        {
            "number": 1,
            "title": "[오류신고] 오류 - 테스트",
            "body": "## 신고 내용\n테스트",
            "state": "open",
            "created_at": utc_created_at,
        }
    )
    if decorated_report["created_at"].strftime("%Y-%m-%d %H:%M") != "2026-05-14 17:17":
        raise AssertionError(f"report time did not render as KST: {decorated_report['created_at']}")
    parsed_report = report_routes._issue_to_report(
        {
            "number": 2,
            "title": "[오류신고] 대출 상태 - 기존 신고",
            "body": "## 신고 내용\n기존 신고 내용\n\n## 문제가 있던 주소\nhttps://example.com",
            "html_url": "https://github.com/pkkong/soulibrary/issues/2",
            "state": "closed",
            "created_at": "2026-05-14T08:17:00Z",
            "closed_at": "2026-05-14T09:00:00Z",
        }
    )
    if (
        parsed_report["category"] != "대출 상태"
        or parsed_report["status_label"] != "종료됨"
        or parsed_report["resolution_message"] != ""
        or parsed_report["resolution_at"] is not None
    ):
        raise AssertionError(f"github issue report did not parse correctly: {parsed_report}")

    dobong_html = """
    <li id="content_450D000228066">
      <p class="pic"><a href="/Kyobo_T3/Content/audio/audio_View.asp?barcode=450D000228066&product_cd=002&category_id=0733">
        <img src="/cover.jpg">
      </a></p>
      <dt><a>최소한의 삼국지</a></dt>
      <dd><em>최태성 / [ 프런트페이지 / 2024 ]</em></dd>
    </li>
    """
    dobong_results = DobongKyoboConnector()._parse_results(
        dobong_html,
        "https://elib.dobong.kr",
        "dobong",
        {"library_name": "도봉", "short_name": "도봉"},
    )
    if not dobong_results or (dobong_results[0].identifiers or {}).get("product_cd") != "002":
        raise AssertionError("dobong live connector did not keep product_cd from result link")

    class FakeStatusResponse:
        def __init__(self, text="", content=None, json_data=None):
            self.text = text
            self.content = content if content is not None else text.encode("utf-8")
            self._json_data = json_data

        def raise_for_status(self):
            return None

        def json(self):
            if self._json_data is None:
                raise ValueError("no json")
            return self._json_data

    class FakeStatusSession:
        def __init__(self, response):
            self.response = response
            self.calls = []

        def get(self, url, params=None, timeout=None, headers=None, verify=None):
            self.calls.append({"url": url, "params": params or {}})
            return self.response

    original_status_session = status_api_routes.get_status_session
    status_api_routes.STATUS_CACHE.clear()
    dobong_session = FakeStatusSession(FakeStatusResponse(text="<span>대출 5 / 5 예약 0</span>"))
    status_api_routes.get_status_session = lambda: dobong_session
    try:
        dobong_status = assert_response(
            client,
            "/api/dobong_status?brcd=450D000228066&product_cd=002",
        )
    finally:
        status_api_routes.get_status_session = original_status_session
        status_api_routes.STATUS_CACHE.clear()
    if dobong_status.get_json().get("product_cd") != "002":
        raise AssertionError(f"dobong status did not preserve product_cd: {dobong_status.get_json()}")
    if (dobong_session.calls[0]["params"] or {}).get("product_cd") != "002":
        raise AssertionError(f"dobong status did not request product_cd=002: {dobong_session.calls}")

    gangnam_html = (
        '<html><body><div class="book_warp"><div class="book_info"><div class="current">'
        '<span>보유 <strong>3</strong></span><span>대출 <strong>2</strong></span>'
        '<span>예약 <strong>0</strong></span></div></div></div>'
        '<input type="hidden" name="book_num" value="Y167892129"></body></html>'
    ).encode("euc-kr")
    gangnam_session = FakeStatusSession(FakeStatusResponse(content=gangnam_html))
    status_api_routes.get_status_session = lambda: gangnam_session
    try:
        gangnam_status = assert_response(
            client,
            "/api/gangnam_status?library_code=gangnam&content_id=Y167892129",
        )
    finally:
        status_api_routes.get_status_session = original_status_session
        status_api_routes.STATUS_CACHE.clear()
    if gangnam_status.get_json().get("status", {}).get("owned") != 3:
        raise AssertionError(f"gangnam EUC-KR status did not parse: {gangnam_status.get_json()}")

    merged_project_hail_mary = merge_live_results(
        [
            LiveSearchResult(
                title="프로젝트 헤일메리",
                author="앤디 위어",
                publisher="알에이치코리아(RHK)",
                library_code="eunpyeong",
                library_name="은평구립전자도서관",
                platform="Eunpyeong",
                identifiers={"content_id": "101619655"},
            ),
            LiveSearchResult(
                title="프로젝트 헤일메리",
                author="Andy Weir",
                publisher="RHK",
                library_code="gangnam",
                library_name="강남구 전자도서관",
                platform="Gangnam",
                identifiers={"content_id": "B9788925521725"},
            ),
        ]
    )
    if len(merged_project_hail_mary) != 1 or merged_project_hail_mary[0]["counts"]["total"] != 2:
        raise AssertionError(f"project hail mary author alias did not merge: {merged_project_hail_mary}")

    merged_unscripted = merge_live_results(
        [
            LiveSearchResult(
                title="언스크립티드(Unscripted)(부의 추월차선 완결판)",
                author="엠제이 드마코",
                publisher="토트",
                library_code="gangnam",
                library_name="강남구 전자도서관",
                platform="Kyobo_New",
            ),
            LiveSearchResult(
                title="언스크립티드",
                author="엠제이 드마코",
                publisher="토트",
                library_code="gangbuk",
                library_name="강북구 전자도서관",
                platform="Kyobo_New",
            ),
            LiveSearchResult(
                title="언스크립티드 : 부의 추월차선 완결판",
                author="엠제이 드마코",
                publisher="토트출판사",
                library_code="yes24_jongno",
                library_name="종로구립도서관",
                platform="YES24",
            ),
        ]
    )
    if len(merged_unscripted) != 1 or merged_unscripted[0]["counts"]["total"] != 3:
        raise AssertionError(f"unscripted title variants did not merge: {merged_unscripted}")

    merged_housemaid = merge_live_results(
        [
            LiveSearchResult(
                title="하우스메이드 2",
                author="프라다 맥파든",
                publisher="북플라자",
                library_code="gangnam",
                library_name="강남구 전자도서관",
                platform="Kyobo_New",
            ),
            LiveSearchResult(
                title="하우스메이드 2 - 하우스메이드의 비밀",
                author="프리다 맥파든 지음, 황성연 옮김",
                publisher="북플라자",
                library_code="yes24_jongno",
                library_name="종로구립도서관",
                platform="YES24",
            ),
            LiveSearchResult(
                title="하우스메이드 3 - 하우스메이드의 집",
                author="프리다 맥파든 지음, 정미정 옮김",
                publisher="북플라자",
                library_code="gangbuk",
                library_name="강북구 전자도서관",
                platform="Kyobo_New",
            ),
            LiveSearchResult(
                title="하우스메이드 3",
                author="프리다 맥파든",
                publisher="북플라자",
                library_code="sen",
                library_name="서울시교육청",
                platform="SeoulEducation",
            ),
        ]
    )
    if len(merged_housemaid) != 2:
        raise AssertionError(f"housemaid series variants did not merge by volume: {merged_housemaid}")

    volume_split = merge_live_results(
        [
            LiveSearchResult(title="테스트 소설(1)", author="테스터", library_code="a", library_name="A"),
            LiveSearchResult(title="테스트 소설(2)", author="테스터", library_code="b", library_name="B"),
        ]
    )
    if len(volume_split) != 2:
        raise AssertionError(f"volume markers should stay separate: {volume_split}")
    if normalize_title_for_group("테스트 제목-부제") != normalize_title_for_group("테스트 제목"):
        raise AssertionError("compact hyphen subtitle should normalize to the base title")
    if normalize_title_for_group("COVID-19 시대") == normalize_title_for_group("COVID"):
        raise AssertionError("technical hyphenated titles should not be cut as compact subtitles")
    if normalize_author("홍길동·김철수") != normalize_author("홍길동"):
        raise AssertionError("middle-dot author separator should keep the first author")

    if not _result_matches_query(
        "언스크립티드",
        "title_author",
        LiveSearchResult(title="언스크립티드", author="엠제이 드마코"),
    ):
        raise AssertionError("query filter rejected a matching title")
    if _result_matches_query(
        "언스크립티드",
        "title_author",
        LiveSearchResult(title="A Select Collection of Old English Plays", author="NULL", publisher="iGB"),
    ):
        raise AssertionError("query filter accepted an unrelated result")

    subscription_merge = merge_live_results(
        [
            LiveSearchResult(
                title="구독형 테스트",
                author="테스터",
                publisher="테스트출판",
                library_code="gangdong_subs",
                library_name="강동구립도서관 (구독)",
                platform="Kyobo_New",
                service_type="Subscription",
                identifiers={"brcd": "SUBS001", "ctts_dvsn_code": "001", "ctgr_id": "001"},
            )
        ]
    )
    if subscription_merge[0]["libraries"][0].get("service_type") != "Subscription":
        raise AssertionError(f"subscription service_type was not preserved: {subscription_merge}")

    bookers_result = BookersConnector()._result(
        "gangbuk_subs",
        {
            "library_name": "강북구립도서관 (구독)",
            "short_name": "강북",
            "service_type": "Subscription",
            "bookers_org_name": "강북구립도서관",
            "bookers_org_code": "UIS0000000737",
            "bookers_uis_code": "UIS0000000737",
        },
        {
            "ucm_code": "UCM0000157794",
            "ucm_title": "프로젝트 헤일메리",
            "ucm_writer": "앤디 위어",
            "ucp_brand": "알에이치코리아(RHK)",
            "ucm_ebook_isbn": "9788925521725",
            "ucm_cover_url": "https://files.bookers.life/cover.jpg",
        },
    )
    if (
        bookers_result.platform != "Bookers"
        or bookers_result.service_type != "Subscription"
        or "bookDetail.do" not in bookers_result.detail_url
        or "ucm_code=UCM0000157794" not in bookers_result.detail_url
        or "paramUisCode=UIS0000000737" not in bookers_result.detail_url
    ):
        raise AssertionError(f"bookers connector did not map subscription result: {bookers_result}")
    # 광진 (구독) moved from 교보 to 부커스: its links carry its own Bookers code.
    gwangjin_subs = live_service.LIBRARIES["gwangjin_subs"]
    gwangjin_result = BookersConnector()._result("gwangjin_subs", gwangjin_subs, {"ucm_code": "UCM0000157794", "ucm_title": "프로젝트 헤일메리"})
    if (gwangjin_subs.get("platform") != "Bookers" or "content_path" in gwangjin_subs or gwangjin_subs.get("cmd")
            or "paramUisCode=UIS0000000819" not in gwangjin_result.detail_url
            or BookersConnector()._result("gwangjin_subs", gwangjin_subs, {}).detail_url
            != "https://www.bookers.life/login.do?requestOrgName=%EA%B4%91%EC%A7%84%EA%B5%AC%EB%A6%BD%EB%8F%84%EC%84%9C%EA%B4%80&requestCode=0000000819"):
        raise AssertionError(f"광진 (구독) should use Bookers code UIS0000000819: {gwangjin_result.detail_url}")
    gangbuk_login = BookersConnector()._result("gangbuk_subs", live_service.LIBRARIES["gangbuk_subs"], {}).detail_url
    if not gangbuk_login.endswith("&requestCode=0000000737"):
        raise AssertionError(f"Bookers login link must not double the UIS prefix: {gangbuk_login}")

    original_live_search = live_search_routes.live_search
    original_cached_detail = live_search_routes.get_cached_live_detail
    original_set_cached_detail = live_search_routes.set_cached_live_detail
    cache_writes = {}
    partial_book = {
        "title": "프로젝트 헤일메리",
        "author": "앤디 위어",
        "publisher": "알에이치코리아",
        "counts": {"kyobo": 1, "yes24": 0, "other": 0, "total": 1},
        "counts_partial": True,
        "libraries": [
            {"code": "eunpyeong", "name": "은평구립전자도서관", "short": "은평", "platform_code": "Eunpyeong"},
        ],
    }
    complete_cached_book = {
        "title": "완성 캐시 테스트",
        "author": "테스터",
        "publisher": "테스트출판",
        "counts": {"kyobo": 1, "yes24": 0, "other": 1, "total": 2},
        "libraries": [
            {"code": "eunpyeong", "name": "은평구립전자도서관", "short": "은평", "platform_code": "Eunpyeong"},
            {"code": "gangnam", "name": "강남구 전자도서관", "short": "강남", "platform_code": "Gangnam"},
        ],
    }
    complete_book = {
        "title": "프로젝트 헤일메리",
        "author": "앤디 위어",
        "publisher": "알에이치코리아",
        "counts": {"kyobo": 1, "yes24": 0, "other": 1, "total": 2},
        "libraries": [
            {"code": "eunpyeong", "name": "은평구립전자도서관", "short": "은평", "platform_code": "Eunpyeong"},
            {"code": "gangnam", "name": "강남구 전자도서관", "short": "강남", "platform_code": "Gangnam"},
        ],
    }
    subscription_book = {
        "title": "구독형 테스트",
        "author": "테스터",
        "publisher": "테스트출판",
        "counts": {"kyobo": 1, "yes24": 0, "other": 0, "total": 1},
        "libraries": [
            {
                "code": "gangdong_subs",
                "name": "강동구립도서관 (구독)",
                "short": "강동",
                "platform_code": "Kyobo_New",
                "service_type": "Subscription",
                "brcd": "SUBS001",
                "ctts_dvsn_code": "001",
                "ctgr_id": "001",
            },
        ],
    }
    long_title = "최소한의 삼국지 : 최태성의 삼국지 고전 특강"
    base_title = "최소한의 삼국지"
    long_title_book = {
        "title": long_title,
        "author": "최태성",
        "publisher": "프런트페이지",
        "counts": {"kyobo": 1, "yes24": 0, "other": 0, "total": 1},
        "libraries": [
            {"code": "eunpyeong", "name": "은평구립전자도서관", "short": "은평", "platform_code": "Eunpyeong"},
        ],
    }
    base_title_book = {
        "title": base_title,
        "author": "최태성",
        "publisher": "프런트페이지",
        "counts": {"kyobo": 1, "yes24": 1, "other": 2, "total": 4},
        "libraries": [
            {"code": "eunpyeong", "name": "은평구립전자도서관", "short": "은평", "platform_code": "Eunpyeong"},
            {"code": "dobong", "name": "도봉구 전자도서관", "short": "도봉", "platform_code": "Kyobo"},
            {"code": "jongno", "name": "종로구립도서관", "short": "종로", "platform_code": "YES24"},
            {"code": "gangnam", "name": "강남구 전자도서관", "short": "강남", "platform_code": "Gangnam"},
        ],
    }
    wrong_author_base_title_book = {
        "title": base_title,
        "author": "다른 저자",
        "publisher": "다른출판",
        "counts": {"kyobo": 9, "yes24": 0, "other": 0, "total": 9},
        "libraries": [
            {"code": "wrong_author", "name": "오탐 도서관", "short": "오탐", "platform_code": "Kyobo_New"},
        ],
    }
    failed_partial_title = "부분 결과 실패 : 부제"
    failed_partial_base_title = "부분 결과 실패"
    failed_partial_book = {
        "title": failed_partial_title,
        "author": "올바른 저자",
        "publisher": "올바른출판",
        "counts": {"kyobo": 1, "yes24": 0, "other": 0, "total": 1},
        "counts_partial": True,
        "libraries": [
            {"code": "partial_only", "name": "부분 도서관", "short": "부분", "platform_code": "Kyobo_New"},
        ],
    }
    wrong_failed_partial_book = {
        "title": failed_partial_base_title,
        "author": "다른 저자",
        "publisher": "다른출판",
        "counts": {"kyobo": 7, "yes24": 0, "other": 0, "total": 7},
        "libraries": [
            {"code": "wrong_failed", "name": "잘못된 도서관", "short": "오류", "platform_code": "Kyobo_New"},
        ],
    }

    def fake_cached_detail(key):
        if not key:
            return None
        if key == "complete-project":
            return complete_cached_book
        if key == "failed-partial":
            return failed_partial_book
        if key != "partial-project":
            raise AssertionError(f"unexpected detail key: {key}")
        return partial_book

    def fake_set_cached_detail(key, item):
        cache_writes[key] = dict(item)

    def fake_live_search(query, field, providers_raw="", libraries_raw="", limit=20, offset=0, refine="", *, deadline=None):
        if query == "프로젝트" and field == "title_author":
            return {"total": 1, "items": [partial_book], "filters": {"providers": [], "libraries": []}, "meta": {}}
        if query == "프로젝트 헤일메리" and field == "title":
            return {"total": 1, "items": [complete_book], "filters": {"providers": [], "libraries": []}, "meta": {}}
        if query == "구독형 테스트" and field == "title":
            return {"total": 1, "items": [subscription_book], "filters": {"providers": [], "libraries": []}, "meta": {}}
        if query == long_title and field == "title":
            return {"total": 1, "items": [long_title_book], "filters": {"providers": [], "libraries": []}, "meta": {}}
        if query == base_title and field == "title":
            return {
                "total": 2,
                "items": [wrong_author_base_title_book, base_title_book],
                "filters": {"providers": [], "libraries": []},
                "meta": {},
            }
        if query in {failed_partial_title, failed_partial_base_title} and field == "title":
            return {
                "total": 1,
                "items": [wrong_failed_partial_book],
                "filters": {"providers": [], "libraries": []},
                "meta": {},
            }
        raise AssertionError(f"unexpected live search: {query} {field}")

    live_search_routes.get_cached_live_detail = fake_cached_detail
    live_search_routes.live_search = fake_live_search
    live_search_routes.set_cached_live_detail = fake_set_cached_detail
    try:
        partial_search = assert_response(
            client,
            "/api/live_search?query=%ED%94%84%EB%A1%9C%EC%A0%9D%ED%8A%B8&field=title_author&limit=20&offset=0",
        ).get_json()
        partial_item = partial_search["items"][0]
        if not partial_item.get("counts_partial") or partial_item.get("summary_url"):
            raise AssertionError(f"broad search card should defer detail hydration: {partial_item}")

        hydrated_detail = assert_response(
            client,
            "/live_book?key=partial-project&title=%ED%94%84%EB%A1%9C%EC%A0%9D%ED%8A%B8+%ED%97%A4%EC%9D%BC%EB%A9%94%EB%A6%AC&author=%EC%95%A4%EB%94%94+%EC%9C%84%EC%96%B4&publisher=%EC%95%8C%EC%97%90%EC%9D%B4%EC%B9%98%EC%BD%94%EB%A6%AC%EC%95%84"
        )
        hydrated_payload = assert_response(
            client,
            "/api/live_book_detail?key=partial-project&title=%ED%94%84%EB%A1%9C%EC%A0%9D%ED%8A%B8+%ED%97%A4%EC%9D%BC%EB%A9%94%EB%A6%AC&author=%EC%95%A4%EB%94%94+%EC%9C%84%EC%96%B4&publisher=%EC%95%8C%EC%97%90%EC%9D%B4%EC%B9%98%EC%BD%94%EB%A6%AC%EC%95%84",
        ).get_json()
        complete_cached_detail = assert_response(
            client,
            "/live_book?key=complete-project&title=%EC%99%84%EC%84%B1+%EC%BA%90%EC%8B%9C+%ED%85%8C%EC%8A%A4%ED%8A%B8",
        )
        subscription_detail = assert_response(
            client,
            "/live_book?title=%EA%B5%AC%EB%8F%85%ED%98%95+%ED%85%8C%EC%8A%A4%ED%8A%B8&author=%ED%85%8C%EC%8A%A4%ED%84%B0&publisher=%ED%85%8C%EC%8A%A4%ED%8A%B8%EC%B6%9C%ED%8C%90",
        )
        subscription_payload = assert_response(
            client,
            "/api/live_book_detail?title=%EA%B5%AC%EB%8F%85%ED%98%95+%ED%85%8C%EC%8A%A4%ED%8A%B8&author=%ED%85%8C%EC%8A%A4%ED%84%B0&publisher=%ED%85%8C%EC%8A%A4%ED%8A%B8%EC%B6%9C%ED%8C%90",
        ).get_json()
        long_title_payload = assert_response(
            client,
            f"/api/live_book_detail?title={quote(long_title)}&author={quote('최태성')}&publisher={quote('프런트페이지')}",
        ).get_json()
        failed_partial_payload = assert_response(
            client,
            f"/api/live_book_detail?key=failed-partial&title={quote(failed_partial_title)}&author={quote('올바른 저자')}&publisher={quote('올바른출판')}",
        ).get_json()
    finally:
        live_search_routes.live_search = original_live_search
        live_search_routes.get_cached_live_detail = original_cached_detail
        live_search_routes.set_cached_live_detail = original_set_cached_detail
    hydrated_body = hydrated_detail.get_data(as_text=True)
    if "은평" not in hydrated_body or "강남" in hydrated_body or "/api/live_book_detail" not in hydrated_body:
        raise AssertionError("live detail should render cached partial result before background hydration")
    if 'data-live-status="1"' in hydrated_body or "도서관에서 확인" not in hydrated_body:
        raise AssertionError("live detail should not request status when required identifiers are missing")
    if "강남" not in (hydrated_payload.get("groups_html") or "") or "은평" not in (hydrated_payload.get("groups_html") or ""):
        raise AssertionError(f"background live detail hydration did not return complete libraries: {hydrated_payload}")
    complete_cached_body = complete_cached_detail.get_data(as_text=True)
    if "완성 캐시 테스트" not in complete_cached_body or "강남" not in complete_cached_body:
        raise AssertionError("live detail did not render complete cached detail directly")

    subscription_body = subscription_detail.get_data(as_text=True)
    if "/api/live_book_detail" not in subscription_body or 'data-service-type="Subscription"' in subscription_body:
        raise AssertionError("uncached live detail should defer subscription library hydration")
    if 'data-service-type="Subscription"' not in (subscription_payload.get("groups_html") or ""):
        raise AssertionError("background live detail did not render subscription service_type")
    selected_long_title_book = long_title_payload.get("book") or {}
    long_title_groups_html = long_title_payload.get("groups_html") or ""
    if selected_long_title_book.get("title") != base_title or selected_long_title_book.get("counts", {}).get("total") != 4:
        raise AssertionError(f"long subtitle detail did not select richer base-title result: {long_title_payload}")
    if "오탐 도서관" in long_title_groups_html or "강남" not in long_title_groups_html:
        raise AssertionError(f"long subtitle detail did not filter by compatible author: {long_title_payload}")
    failed_partial_book_payload = failed_partial_payload.get("book") or {}
    if failed_partial_book_payload.get("title") != failed_partial_title:
        raise AssertionError(f"failed detail hydration should fall back to the partial book: {failed_partial_payload}")
    if cache_writes.get("failed-partial", {}).get("counts_partial") is not True:
        raise AssertionError(f"failed detail hydration must not mark partial fallback complete: {cache_writes}")
    if "잘못된 도서관" in (failed_partial_payload.get("groups_html") or ""):
        raise AssertionError(f"failed detail hydration accepted a mismatched high-count result: {failed_partial_payload}")
    subscription_groups_html = subscription_payload.get("groups_html") or ""
    # 12-18: a 구독형 row says 대출 가능; "구독형" is the line the page writes under the name.
    if 'data-live-status="1"' in subscription_groups_html or 'data-service-type="Subscription"' not in subscription_groups_html \
            or "대출 가능" not in subscription_groups_html:
        raise AssertionError("subscription libraries should render without live status polling")
    if "status-available" not in subscription_groups_html or "is-muted" in subscription_groups_html:
        raise AssertionError("subscription libraries should render with available styling")
    if "도서관에서 확인" not in subscription_detail.get_data(as_text=True):
        raise AssertionError("live detail status failures should fall back to a library-check label")

    eunpyeong_session = FakeStatusSession(FakeStatusResponse(json_data={
        "data": {
            "contentKey": "101619655",
            "copys": 2,
            "loanCnt": 2,
            "reserveCnt": 97,
        }
    }))
    status_api_routes.get_status_session = lambda: eunpyeong_session
    try:
        eunpyeong_status = assert_response(
            client,
            "/api/eunpyeong_status?content_id=101619655",
        )
    finally:
        status_api_routes.get_status_session = original_status_session
        status_api_routes.STATUS_CACHE.clear()
    eunpyeong_payload = eunpyeong_status.get_json()
    if eunpyeong_payload.get("status", {}).get("total") != 2 or eunpyeong_payload.get("status", {}).get("reserved") != 97:
        raise AssertionError(f"eunpyeong current API status did not parse: {eunpyeong_payload}")
    eunpyeong_call = eunpyeong_session.calls[0]
    if "api/service/content/detail" not in eunpyeong_call["url"] or eunpyeong_call["params"].get("id") != "101619655":
        raise AssertionError(f"eunpyeong status did not request current detail API: {eunpyeong_session.calls}")

    original_get = report_routes.requests.get
    original_post = report_routes.requests.post
    github_env_names = ("GITHUB_ISSUE_TOKEN", "GITHUB_TOKEN", "GITHUB_ISSUE_REPO")
    original_github_env = {name: os.environ.get(name) for name in github_env_names}

    def restore_github_env():
        for name, value in original_github_env.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value

    class FakeIssueListResponse:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return [
                {
                    "number": 124,
                    "title": "[오류신고] 대출 상태 - 해결된 신고입니다.",
                    "body": "## 신고 내용\n해결된 신고입니다.",
                    "html_url": "https://github.com/pkkong/soulibrary/issues/124",
                    "comments_url": "https://api.github.com/repos/pkkong/soulibrary/issues/124/comments",
                    "comments": 1,
                    "state": "closed",
                    "state_reason": "completed",
                    "created_at": "2026-05-14T08:18:00Z",
                    "closed_at": "2026-05-14T09:00:00Z",
                    "updated_at": "2026-05-14T09:00:00Z",
                },
                {
                    "number": 122,
                    "title": "[오류신고] 오류 - 기존 신고 내용입니다.",
                    "body": "## 신고 내용\n기존 신고 내용입니다.\n\n## 문제가 있던 주소\nhttps://example.com/search",
                    "html_url": "https://github.com/pkkong/soulibrary/issues/122",
                    "state": "open",
                    "created_at": "2026-05-14T08:17:00Z",
                },
                {
                    "number": 14,
                    "title": "Not a report",
                    "pull_request": {},
                    "state": "closed",
                    "created_at": "2026-05-14T08:18:00Z",
                },
            ]

    class FakeIssueCommentsResponse:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return [
                {
                    "body": "## 처리 결과\n조치 완료\n수정 후 배포 완료했습니다.",
                    "author_association": "OWNER",
                    "created_at": "2026-05-14T09:00:00Z",
                }
            ]

    class FakeIssueResponse:
        status_code = 201

        def __init__(self, payload):
            self.payload = payload

        def raise_for_status(self):
            return None

        def json(self):
            return {
                "number": 123,
                "title": self.payload.get("title") or "[오류신고] 오류 - 자동 테스트 신고 내용입니다.",
                "body": self.payload.get("body") or "## 신고 내용\n자동 테스트 신고 내용입니다.",
                "html_url": "https://github.com/pkkong/soulibrary/issues/123",
                "state": "open",
                "created_at": "2026-05-14T08:17:00Z",
            }

    class FakeIssueFailureResponse:
        status_code = 500

        def raise_for_status(self):
            raise RuntimeError("fake issue creation failure")

    def fake_issue_get(url, headers=None, params=None, timeout=None, allow_redirects=True):
        if allow_redirects:
            raise AssertionError("GitHub list and comment reads must not follow redirects")
        if url == "https://api.github.com/repos/pkkong/soulibrary/issues/124/comments":
            return FakeIssueCommentsResponse()
        if url != "https://api.github.com/repos/pkkong/soulibrary/issues":
            raise AssertionError(f"unexpected issue list url: {url}")
        if not params or params.get("state") != "all":
            raise AssertionError(f"unexpected issue list params: {params}")
        return FakeIssueListResponse()

    issue_post_calls = {"count": 0}

    def fake_issue_post(url, headers=None, json=None, timeout=None):
        issue_post_calls["count"] += 1
        if url != "https://api.github.com/repos/pkkong/soulibrary/issues":
            raise AssertionError(f"unexpected issue url: {url}")
        body = (json or {}).get("body", "")
        if "## 연락처" in body or "tester@example.com" in body:
            raise AssertionError("report submission must not publish a contact field")
        if "저장 실패 테스트입니다." in body:
            return FakeIssueFailureResponse()
        if not json or (
            "자동 테스트 신고 내용입니다." not in body
            and "JSON 테스트 신고 내용입니다." not in body
        ):
            raise AssertionError(f"unexpected issue payload: {json}")
        return FakeIssueResponse(json)

    for env_name in github_env_names:
        os.environ.pop(env_name, None)
    report_source_url = "https://www.soulib.kr/search?q=언스크립티드&field=title_author"
    prefilled_report = assert_response(client, f"/reports?url={quote(report_source_url, safe='')}")
    prefilled_body = prefilled_report.get_data(as_text=True)
    if 'value="https://www.soulib.kr/search"' not in prefilled_body or "언스크립티드" in prefilled_body or "field=title_author" in prefilled_body:
        raise AssertionError("reports page must prefill only the page kind, without search words")
    shelf_report = assert_response(client, f"/reports?url={quote('https://www.soulib.kr/shelf/SMOKESLUG42', safe='')}")
    shelf_report_body = shelf_report.get_data(as_text=True)
    if "SMOKESLUG42" in shelf_report_body or 'value="https://www.soulib.kr/shelf/shared"' not in shelf_report_body:
        raise AssertionError("reports page must not prefill a shared shelf link")
    if 'placeholder="https://www.soulib.kr/search"' not in shelf_report_body:
        raise AssertionError("report URL example must not suggest a search word")

    missing_store = assert_response(client, "/reports")
    missing_store_body = missing_store.get_data(as_text=True)
    if "report-form" not in missing_store_body:
        raise AssertionError("reports page did not render expected markup")
    if "GitHub Issues 저장소 연결에 실패했습니다" in missing_store_body:
        raise AssertionError("reports page blocked initial render on GitHub store status")
    missing_recent = client.get("/api/reports/recent")
    if missing_recent.status_code != 503:
        raise AssertionError(f"missing report store API returned {missing_recent.status_code}, expected 503")
    if missing_recent.headers.get("X-Robots-Tag") != "noindex, nofollow":
        raise AssertionError("reports API must send X-Robots-Tag noindex,nofollow")
    missing_recent_payload = missing_recent.get_json()
    missing_recent_html = missing_recent_payload.get("html") or ""
    if "최근 접수 목록을 잠시 불러오지 못했어요" not in missing_recent_html:
        raise AssertionError("reports API did not show the customer-facing unavailable message")
    if "GitHub" in missing_recent_html or "GITHUB_ISSUE_TOKEN" in missing_recent_html:
        raise AssertionError("reports API leaked internal report-store details")

    os.environ["GITHUB_ISSUE_TOKEN"] = "smoke-test-token"
    os.environ["GITHUB_ISSUE_REPO"] = "pkkong/soulibrary"
    report_routes.requests.get = fake_issue_get
    reports_shell = assert_response(client, "/reports")
    reports_body = reports_shell.get_data(as_text=True)
    if "기존 신고 내용입니다" not in reports_body or "이슈 #122" not in reports_body:
        recent_reports = assert_response(client, "/api/reports/recent")
        reports_body = recent_reports.get_json().get("html") or ""
    if "기존 신고 내용입니다" not in reports_body or "이슈 #122" not in reports_body:
        raise AssertionError("reports page did not render GitHub issues as the report store")
    if "처리 안내" not in reports_body:
        raise AssertionError("reports page did not render customer-facing resolution heading")
    if "신고하신 문제를 해결했어요." not in reports_body or "해결됨" not in reports_body:
        raise AssertionError("reports page did not render customer-facing resolution message")
    if "수정 후 배포 완료했습니다" in reports_body:
        raise AssertionError("reports page leaked developer-facing issue comments")

    report_routes.requests.post = fake_issue_post
    try:
        submission = client.post(
            "/reports",
            data={
                "category": "오류",
                "message": "자동 테스트 신고 내용입니다.",
                "page_url": "https://example.com/search",
                "contact": "",
            },
            follow_redirects=False,
        )
        invalid_api_submission = client.post(
            "/api/reports",
            json={"category": "오류", "message": "짧음", "page_url": "https://example.com/search"},
        )
        trap_call_count = issue_post_calls["count"]
        trap_api_submission = client.post(
            "/api/reports",
            json={
                "category": "오류",
                "message": "허니팟 테스트 신고 내용입니다.",
                "page_url": "https://example.com/search",
                "website": "https://spam.example.com",
            },
        )
        trap_post_call_count = issue_post_calls["count"]
        json_submission = client.post(
            "/api/reports",
            json={
                "category": "오류",
                "message": "JSON 테스트 신고 내용입니다.",
                "page_url": "https://example.com/toss",
                "contact": "tester@example.com",
            },
        )
        failed_api_submission = client.post(
            "/api/reports",
            json={
                "category": "오류",
                "message": "저장 실패 테스트입니다.",
                "page_url": "https://example.com/failure",
            },
        )
    finally:
        report_routes.requests.get = original_get
        report_routes.requests.post = original_post

    if submission.status_code != 201:
        body = submission.get_data(as_text=True)[:500]
        raise AssertionError(f"report submission failed with {submission.status_code}: {body}")
    submission_body = submission.get_data(as_text=True)
    if "신고를 접수했어요" not in submission_body:
        raise AssertionError("report saved confirmation did not render after submission")
    if "방금 접수" not in submission_body or "자동 테스트 신고 내용입니다." not in submission_body:
        raise AssertionError("newly submitted report was not shown immediately")
    if "이슈 #123" not in submission_body:
        raise AssertionError("newly submitted GitHub issue link was not shown immediately")
    if invalid_api_submission.status_code != 400:
        raise AssertionError(f"invalid JSON report returned {invalid_api_submission.status_code}, expected 400")
    invalid_api_payload = invalid_api_submission.get_json()
    if "어떤 문제가 있었는지" not in (invalid_api_payload.get("error") or ""):
        raise AssertionError("invalid JSON report did not reuse report message validation")
    if trap_api_submission.status_code != 200:
        raise AssertionError(f"honeypot JSON report returned {trap_api_submission.status_code}, expected 200")
    if trap_post_call_count != trap_call_count:
        raise AssertionError("honeypot JSON report attempted to create a GitHub issue")
    trap_payload = trap_api_submission.get_json()
    if not trap_payload.get("ok") or trap_payload.get("report") is not None:
        raise AssertionError("honeypot JSON report did not return a success-like JSON response")
    if json_submission.status_code != 201:
        body = json_submission.get_data(as_text=True)[:500]
        raise AssertionError(f"JSON report submission failed with {json_submission.status_code}: {body}")
    json_payload = json_submission.get_json()
    json_report = json_payload.get("report") or {}
    if not json_payload.get("ok") or json_report.get("issue_number") != 123:
        raise AssertionError(f"JSON report submission did not return created report summary: {json_payload}")
    if json_report.get("message") != "JSON 테스트 신고 내용입니다.":
        raise AssertionError("JSON report summary did not preserve cleaned message")
    if json_report.get("page_url") != "https://example.com/toss":
        raise AssertionError("JSON report summary did not preserve page_url")
    if failed_api_submission.status_code != 500:
        raise AssertionError(f"failed JSON report returned {failed_api_submission.status_code}, expected 500")
    failed_payload = failed_api_submission.get_json()
    if failed_payload.get("error") != report_routes.REPORT_SAVE_ERROR:
        raise AssertionError("failed JSON report did not return customer-facing save error")

    report_routes.requests.get = fake_issue_get
    os.environ["GITHUB_ISSUE_TOKEN"] = "smoke-test-token"
    os.environ["GITHUB_ISSUE_REPO"] = "pkkong/soulibrary"
    try:
        saved = assert_response(client, "/reports?saved=1")
    finally:
        report_routes.requests.get = original_get
        restore_github_env()
    if "신고를 접수했어요" not in saved.get_data(as_text=True):
        raise AssertionError("report saved confirmation did not render")

    shared_shelves_tmp.unlink(missing_ok=True)
    print("smoke_test: ok")


if __name__ == "__main__":
    main()
