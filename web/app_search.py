import os
import time
import re
import json
import secrets
import traceback
import hashlib
from datetime import date, datetime, timedelta, timezone
from urllib.parse import quote, unquote_to_bytes, urlencode

from db import get_db, using_postgres
from flask import Flask, render_template, request, jsonify, send_from_directory, Response, abort, url_for, redirect
from werkzeug.middleware.proxy_fix import ProxyFix
from blog_comments import create_blog_comment, get_blog_comments
from markupsafe import Markup, escape
from blog_posts import get_blog_categories, get_blog_post, get_blog_posts, keep_particles
from config import LIBRARIES, PLATFORM_LABELS, LIBRARY_SHORT
from seo_books import _catalog_summary, catalog_generated_at, find_seo_book, foreign_edition, get_related_seo_books, get_seo_book_by_slug, get_seo_books, library_guide_key
from library_guides import get_library_guide, get_library_guides, guides_by_app, loan_summary
import guide_availability
import guide_books
import book_page_changes
from home_links import daily_books, home_guides
from book_stories import get_book_story
from live_search_routes import live_search_bp
from report_routes import report_bp
from live_search.service import live_search as run_live_search
from status_api_routes import (
    bookcube_base_url,
    build_kyobo_detail_url,
    status_api_bp,
    yes24_base_url,
)

# Static files live in public/static: on Vercel the CDN serves public/ itself, so /static/... never
# starts the function. Locally Flask serves the same folder at the same address.
STATIC_ROOT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "public", "static")
app = Flask(__name__, static_folder=STATIC_ROOT, static_url_path="/static")


@app.template_filter("kdate")
def kdate_filter(value):
    """'2026-12-03' -> '12월 3일' (screen text only; other strings pass through)."""
    match = re.fullmatch(r"\d{4}-(\d{2})-(\d{2})", str(value or "").strip())
    return f"{int(match.group(1))}월 {int(match.group(2))}일" if match else value


@app.template_filter("keep_particles")
def keep_particles_filter(text):
    """Escaped text with each closing bracket held to its particle (see blog_posts.keep_particles)."""
    return Markup(keep_particles(str(escape(text or ""))))
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)


class _NormalizePathInfo:
    """Make PATH_INFO follow the WSGI convention (raw UTF-8 bytes as latin-1 text).

    Some serverless runtimes pass non-ASCII paths still percent-encoded or already
    decoded to Unicode; either way Korean slugs like /books/소년이-온다 404 without this.
    """

    def __init__(self, wsgi_app):
        self.wsgi_app = wsgi_app

    def __call__(self, environ, start_response):
        path = environ.get("PATH_INFO") or ""
        try:
            if any(ord(char) > 255 for char in path):
                environ["PATH_INFO"] = path.encode("utf-8").decode("latin-1")
            elif "%" in path:
                raw = unquote_to_bytes(path)
                if any(byte > 127 for byte in raw):
                    raw.decode("utf-8")
                    environ["PATH_INFO"] = raw.decode("latin-1")
        except (UnicodeError, ValueError):
            pass
        return self.wsgi_app(environ, start_response)


app.wsgi_app = _NormalizePathInfo(app.wsgi_app)
app.register_blueprint(status_api_bp)
app.register_blueprint(live_search_bp)
app.register_blueprint(report_bp)


# Firebase Hosting holds a streamed answer back until it is complete, so the search page's first
# results would wait for the last library. When this is set (the Cloud Run service's own https
# origin), only the streamed search request goes straight there; everything else, the fallback
# request included, stays on the page's own address. Empty means same origin, as before.
# The page origins must also be listed in API_CORS_ALLOWED_ORIGINS.
def _search_stream_origin():
    value = (os.environ.get("SEARCH_STREAM_ORIGIN") or "").strip().rstrip("/")
    if re.fullmatch(r"https://[a-z0-9.-]+", value) or re.fullmatch(r"http://(localhost|127\.0\.0\.1):\d+", value):
        return value  # local addresses only for trying this out on one machine
    return ""


@app.context_processor
def search_stream_context():
    return {"search_stream_origin": _search_stream_origin()}


@app.context_processor
def library_registry_context():
    return {"library_registry": [
        {"code": code, "name": LIBRARY_SHORT.get(code, info.get("library_name") or info.get("name") or code),
         # 소장(빌려서 읽기) / 구독(바로 읽기): one checkbox column each in the library lists.
         "kind": "subs" if info.get("service_type") == "Subscription" else "owned"}
        for code, info in LIBRARIES.items()
    ]}


if os.environ.get("ENABLE_CURATION_ADMIN", "").strip().lower() in {"1", "true", "yes", "on"}:
    from data_quality_admin import data_quality_bp

    app.register_blueprint(data_quality_bp)

DEFAULT_API_CORS_ALLOWED_ORIGINS = (
    "https://soulib.apps.tossmini.com",
    "https://soulib.private-apps.tossmini.com",
    "http://localhost:5173",
    "http://127.0.0.1:5173",
)
API_CORS_ALLOWED_ORIGINS_ENV = "API_CORS_ALLOWED_ORIGINS"
API_CORS_ALLOWED_METHODS = "GET, POST, OPTIONS"
API_CORS_ALLOWED_HEADERS = "Accept, Content-Type"
API_CORS_MAX_AGE = "600"


def _split_env_list(value):
    return [item.strip() for item in re.split(r"[,\s]+", str(value or "")) if item.strip()]


def _normalize_cors_origin(origin):
    return str(origin or "").strip().rstrip("/")


def _api_cors_allowed_origins():
    origins = list(DEFAULT_API_CORS_ALLOWED_ORIGINS)
    for origin in _split_env_list(os.environ.get(API_CORS_ALLOWED_ORIGINS_ENV)):
        origin = _normalize_cors_origin(origin)
        if origin not in origins:
            origins.append(origin)
    return set(origins)


def _is_api_request():
    return request.path.startswith("/api/")


def _allowed_cors_origin():
    origin = _normalize_cors_origin(request.headers.get("Origin"))
    if origin and origin in _api_cors_allowed_origins():
        return origin
    return ""


def _append_vary_origin(response):
    vary_values = [value.strip() for value in response.headers.get("Vary", "").split(",") if value.strip()]
    if not any(value.lower() == "origin" for value in vary_values):
        vary_values.append("Origin")
    response.headers["Vary"] = ", ".join(vary_values)
    return response


def _apply_api_cors_headers(response):
    if not _is_api_request():
        return response

    if request.headers.get("Origin"):
        response = _append_vary_origin(response)

    allowed_origin = _allowed_cors_origin()
    if not allowed_origin:
        return response

    response.headers["Access-Control-Allow-Origin"] = allowed_origin
    response.headers["Access-Control-Allow-Methods"] = API_CORS_ALLOWED_METHODS
    response.headers["Access-Control-Allow-Headers"] = API_CORS_ALLOWED_HEADERS
    response.headers["Access-Control-Max-Age"] = API_CORS_MAX_AGE
    return response


@app.before_request
def handle_api_cors_preflight():
    if _is_api_request() and request.method == "OPTIONS":
        return _apply_api_cors_headers(Response(status=204, mimetype="text/plain"))
    return None


@app.after_request
def add_html_no_cache_headers(response):
    response = _apply_api_cors_headers(response)
    if _is_api_request():
        response.headers.setdefault("X-Robots-Tag", "noindex, nofollow")
    if response.content_type and response.content_type.startswith("text/html"):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
    elif response.status_code == 200 and request.path.startswith("/static/"):
        response.headers["Cache-Control"] = static_cache_control(request.path, request.args)
    return response


def static_cache_control(path, args):
    """Browser cache for files the app serves itself (on Vercel the CDN serves public/ and this never runs).
    A file asked for with ?v= changes its address whenever it changes, so it is kept a year; an image
    without one is kept a day; anything else (data files) only five minutes."""
    if args.get("v"):
        return "public, max-age=31536000, immutable"
    if path.startswith("/static/img/"):
        return "public, max-age=86400"
    return "public, max-age=300"

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SHARED_SHELVES_FILE = os.environ.get("SHARED_SHELVES_FILE", os.path.join(ROOT_DIR, "data", "shared_shelves.json"))
SHARED_SHELVES_STORAGE = os.environ.get("SHARED_SHELVES_STORAGE", "auto").strip().lower()
MAX_SHARED_SHELF_BOOKS = 200
SHARED_SHELF_SLUG_LENGTH = 16
LIB_DETAIL_TTL_SEC = int(os.environ.get("LIB_DETAIL_TTL", "300"))
LIB_DETAIL_CACHE = {}
SITEMAP_PAGE_SIZE = min(int(os.environ.get("SITEMAP_PAGE_SIZE", "50000")), 50000)
SITEMAP_TTL_SEC = int(os.environ.get("SITEMAP_TTL", "21600"))
SITEMAP_CACHE = {"ts": 0, "count": 0, "pages": 0}
SITEMAP_PAGE_CACHE = {}
HOLDINGS_COLUMNS = None
LEGACY_DB_AVAILABLE = None
SHARED_SHELVES_TABLE_READY = False
SUBSCRIPTION_TAG_PATTERN = re.compile(r"\s*\[구독형전자책\]\s*")


def _get_holdings_columns(conn):
    global HOLDINGS_COLUMNS
    if HOLDINGS_COLUMNS is not None:
        return HOLDINGS_COLUMNS
    try:
        cur = conn.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_name='holdings';"
        )
        rows = cur.fetchall()
        HOLDINGS_COLUMNS = {r.get("column_name") for r in rows if r.get("column_name")}
    except Exception as e:
        print(f"[status error] {e}")
        print(traceback.format_exc())
        HOLDINGS_COLUMNS = set()
    return HOLDINGS_COLUMNS


def get_db_conn():
    return get_db()


def _legacy_postgres_tables_available():
    conn = get_db_conn()
    try:
        cur = conn.execute(
            """
            SELECT table_name
              FROM information_schema.tables
             WHERE table_schema = 'public'
               AND table_name IN ('books', 'holdings');
            """
        )
        tables = set()
        for row in cur.fetchall():
            table_name = row.get("table_name") if isinstance(row, dict) else row[0]
            if table_name:
                tables.add(table_name)
        return {"books", "holdings"}.issubset(tables)
    finally:
        conn.close()


def legacy_db_available():
    global LEGACY_DB_AVAILABLE
    if LEGACY_DB_AVAILABLE is not None:
        return LEGACY_DB_AVAILABLE
    if not using_postgres():
        LEGACY_DB_AVAILABLE = False
        return False
    try:
        LEGACY_DB_AVAILABLE = _legacy_postgres_tables_available()
    except Exception as e:
        print(f"[db warning] legacy books/holdings unavailable: {e}")
        LEGACY_DB_AVAILABLE = False
    return LEGACY_DB_AVAILABLE


def clean_display_title(value):
    text = str(value or "")
    text = SUBSCRIPTION_TAG_PATTERN.sub(" ", text)
    return re.sub(r"\s+", " ", text).strip()


def _clean_shared_text(value, limit=200):
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def _shared_shelves_use_postgres():
    if SHARED_SHELVES_STORAGE == "postgres":
        return True
    if SHARED_SHELVES_STORAGE == "json":
        return False
    if SHARED_SHELVES_STORAGE != "auto":
        raise RuntimeError(f"Unsupported SHARED_SHELVES_STORAGE value: {SHARED_SHELVES_STORAGE}")
    # On Vercel and Cloud Run (K_SERVICE) the disk is thrown away, so a JSON file would lose shelves.
    if (os.environ.get("VERCEL") or os.environ.get("K_SERVICE")) and not using_postgres():
        raise RuntimeError("Vercel shared shelves require DATABASE_URL or DB_HOST.")
    return using_postgres()


def _shared_shelves_available():
    """A place to save shared shelves is set up. Without one (Cloud Run with no database yet)
    the share button stays off the shelf screen; it comes back once storage is set."""
    try:
        return not _shared_shelves_use_postgres() or using_postgres()
    except RuntimeError:
        return False


def _require_shared_shelves_postgres_config():
    if not using_postgres():
        raise RuntimeError("SHARED_SHELVES_STORAGE=postgres requires DATABASE_URL or DB_HOST.")


def _shared_shelf_timestamp(value):
    if not value:
        return ""
    if hasattr(value, "isoformat"):
        return value.replace(microsecond=0).isoformat().replace("+00:00", "Z")
    return str(value)


def _shared_shelf_from_row(row):
    if not row:
        return None
    books = row.get("books") or []
    if isinstance(books, str):
        try:
            books = json.loads(books)
        except Exception:
            books = []
    return {
        "slug": row.get("slug") or "",
        "title": row.get("title") or "공유 서재",
        "description": row.get("description") or "",
        "books": books if isinstance(books, list) else [],
        "view_count": int(row.get("view_count") or 0),
        "created_at": _shared_shelf_timestamp(row.get("created_at")),
        "updated_at": _shared_shelf_timestamp(row.get("updated_at")),
    }


def _ensure_shared_shelves_table(conn):
    global SHARED_SHELVES_TABLE_READY
    if SHARED_SHELVES_TABLE_READY:
        return
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS shared_shelves (
            id BIGSERIAL PRIMARY KEY,
            slug VARCHAR(40) NOT NULL UNIQUE,
            title TEXT NOT NULL,
            description TEXT,
            books JSONB NOT NULL,
            view_count INTEGER NOT NULL DEFAULT 0,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            deleted_at TIMESTAMPTZ
        );
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_shared_shelves_slug ON shared_shelves(slug);")
    conn.commit()
    SHARED_SHELVES_TABLE_READY = True


def _generate_shared_shelf_slug():
    alphabet = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
    return "".join(secrets.choice(alphabet) for _ in range(SHARED_SHELF_SLUG_LENGTH))


def _load_shared_shelves():
    if not os.path.exists(SHARED_SHELVES_FILE):
        return {}
    try:
        with open(SHARED_SHELVES_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data
    except Exception as e:
        print(f"[shelf warning] shared shelf load failed: {e}")
    return {}


def _save_shared_shelves(data):
    os.makedirs(os.path.dirname(SHARED_SHELVES_FILE), exist_ok=True)
    tmp_path = f"{SHARED_SHELVES_FILE}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp_path, SHARED_SHELVES_FILE)


def _create_shared_shelf_json(title, description, books):
    store = _load_shared_shelves()
    slug = _generate_shared_shelf_slug()
    while slug in store:
        slug = _generate_shared_shelf_slug()
    created_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    shelf = {
        "slug": slug,
        "title": title,
        "description": description,
        "books": books,
        "view_count": 0,
        "created_at": created_at,
        "updated_at": created_at,
    }
    store[slug] = shelf
    _save_shared_shelves(store)
    return shelf


def _get_shared_shelf_json(slug, increment_view=False):
    store = _load_shared_shelves()
    shelf = store.get(slug)
    if not shelf:
        return None
    if increment_view:
        shelf["view_count"] = int(shelf.get("view_count") or 0) + 1
        store[slug] = shelf
        _save_shared_shelves(store)
    return shelf


def _create_shared_shelf_postgres(title, description, books):
    _require_shared_shelves_postgres_config()
    conn = get_db_conn()
    try:
        _ensure_shared_shelves_table(conn)
        for _ in range(5):
            slug = _generate_shared_shelf_slug()
            existing = conn.execute("SELECT 1 AS exists FROM shared_shelves WHERE slug = ?", (slug,)).fetchone()
            if existing:
                continue
            cur = conn.execute(
                """
                INSERT INTO shared_shelves (slug, title, description, books)
                VALUES (?, ?, ?, ?::jsonb)
                RETURNING slug, title, description, books, view_count, created_at, updated_at;
                """,
                (slug, title, description, json.dumps(books, ensure_ascii=False)),
            )
            row = cur.fetchone()
            conn.commit()
            return _shared_shelf_from_row(row)
        raise RuntimeError("shared shelf slug generation failed")
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _get_shared_shelf_postgres(slug, increment_view=False):
    _require_shared_shelves_postgres_config()
    conn = get_db_conn()
    try:
        _ensure_shared_shelves_table(conn)
        if increment_view:
            cur = conn.execute(
                """
                UPDATE shared_shelves
                   SET view_count = view_count + 1
                 WHERE slug = ? AND deleted_at IS NULL
             RETURNING slug, title, description, books, view_count, created_at, updated_at;
                """,
                (slug,),
            )
            row = cur.fetchone()
            conn.commit()
            return _shared_shelf_from_row(row)
        cur = conn.execute(
            """
            SELECT slug, title, description, books, view_count, created_at, updated_at
              FROM shared_shelves
             WHERE slug = ? AND deleted_at IS NULL;
            """,
            (slug,),
        )
        return _shared_shelf_from_row(cur.fetchone())
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _create_shared_shelf(title, description, books):
    if _shared_shelves_use_postgres():
        return _create_shared_shelf_postgres(title, description, books)
    return _create_shared_shelf_json(title, description, books)


def _get_shared_shelf(slug, increment_view=False):
    if _shared_shelves_use_postgres():
        return _get_shared_shelf_postgres(slug, increment_view=increment_view)
    return _get_shared_shelf_json(slug, increment_view=increment_view)


def _normalize_shared_book(raw):
    if not isinstance(raw, dict):
        return None
    title = _clean_shared_text(raw.get("title"), 160)
    if not title:
        return None
    counts = raw.get("counts") if isinstance(raw.get("counts"), dict) else {}
    image_candidates = raw.get("image_candidates") if isinstance(raw.get("image_candidates"), list) else []
    def _count_value(key):
        try:
            return max(0, int(counts.get(key) or 0))
        except Exception:
            return 0
    def _cover_candidate(value):
        if isinstance(value, str):
            url = _clean_shared_text(value, 500)
        elif isinstance(value, dict):
            url = _clean_shared_text(value.get("url") or value.get("image_url"), 500)
        else:
            url = ""
        if not url or not (url.startswith("http://") or url.startswith("https://") or url.startswith("//")):
            return None
        return {"url": f"https:{url}" if url.startswith("//") else url}
    return {
        "key": _clean_shared_text(raw.get("key"), 160),
        "title": title,
        "author": _clean_shared_text(raw.get("author"), 120),
        "publisher": _clean_shared_text(raw.get("publisher"), 120),
        "image_url": _clean_shared_text(raw.get("image_url"), 500),
        "image_candidates": [
            candidate
            for candidate in (_cover_candidate(value) for value in image_candidates[:8])
            if candidate
        ],
        "live_detail_key": _clean_shared_text(raw.get("live_detail_key"), 80),
        "live_detail_url": _clean_shared_text(raw.get("live_detail_url"), 500),
        "book_id": raw.get("book_id") if isinstance(raw.get("book_id"), int) else None,
        "counts": {
            "kyobo": _count_value("kyobo"),
            "yes24": _count_value("yes24"),
            "other": _count_value("other"),
            "total": _count_value("total"),
        },
        "note": _clean_shared_text(raw.get("note"), 500),
    }


def _shared_shelf_public_url(slug):
    return _public_url(f"/shelf/{slug}")


def _sitemap_base_url():
    base = os.environ.get("PUBLIC_BASE_URL") or os.environ.get("SITEMAP_BASE_URL")
    if base:
        return base.rstrip("/")
    return request.url_root.rstrip("/")


def _public_url(path="/"):
    base = _sitemap_base_url()
    if not path.startswith("/"):
        path = f"/{path}"
    return f"{base}{path}"


def _seo_book_live_detail_url(book):
    pinned = (book.get("link_title") or book["title"]) != book["title"]
    # The recorded card's full title: '… 1: 김부장 편' and '… 1' are separate search cards.
    title = book["snapshot"]["matched_title"] if pinned else book["title"]
    params = {
        "title": title,
        "author": book.get("author") or "",
        "publisher": book.get("publisher") or "",
    }
    if pinned:
        # Many library search boxes find '토지. 15(4부 3권)' by '토지' but not by '토지 15'.
        params["work"] = book["title"]
    return f"/api/live_book_detail?{urlencode(params)}"


def _seo_book_structured_data(book, canonical_url):
    data = {
        "@type": "Book",
        "name": book.get("link_title") or book["title"],
        "url": canonical_url,
        "description": book["summary"],
        "inLanguage": "ko",
        "bookFormat": "https://schema.org/EBook",
    }
    if book.get("author"):
        data["author"] = {"@type": "Person", "name": book["author"]}
    if book.get("publisher"):
        data["publisher"] = {"@type": "Organization", "name": book["publisher"]}
    image_url = (book.get("snapshot") or {}).get("image_url")
    if image_url:
        data["image"] = image_url
    breadcrumbs = {
        "@type": "BreadcrumbList",
        "itemListElement": [
            {"@type": "ListItem", "position": 1, "name": "Soulib", "item": _public_url("/")},
            {"@type": "ListItem", "position": 2, "name": "전자책", "item": _public_url("/books")},
            {"@type": "ListItem", "position": 3, "name": book.get("link_title") or book["title"], "item": canonical_url},
        ],
    }
    return {"@context": "https://schema.org", "@graph": [data, breadcrumbs]}


def _home_structured_data(canonical_url):
    return {
        "@context": "https://schema.org",
        "@type": "WebApplication",
        "name": "서울시 전자도서 통합검색",
        "alternateName": "서울시 전자도서 통합검색",
        "url": canonical_url,
        "applicationCategory": "SearchApplication",
        "operatingSystem": "Web",
        "description": "서울의 전자도서관 보유 현황과 대출 가능 여부를 한 번에 확인하는 전자책 통합검색 서비스입니다.",
        "offers": {"@type": "Offer", "price": "0", "priceCurrency": "KRW"},
    }


SEO_LANDING_PAGES = {
    "ebook-search": {
        "path": "/ebook-search",
        "title": "전자책 검색 | 서울 전자도서관 보유 현황 통합검색",
        "description": "서울 전자도서관의 전자책 보유 도서관과 공급사 경로를 먼저 확인하세요. Soulib에서 검색한 뒤 연결된 기관 화면에서 대출 상태를 확인할 수 있습니다.",
        "h1": "전자책 검색",
        "lead": "서울 전자도서관에 있는 책을 먼저 찾고, 보유 도서관과 공급사를 이어서 확인합니다.",
        "placeholder": "읽고 싶은 책 제목 검색",
        "default_query": "",
        "examples": (
            ("불편한 편의점", "/search?q=%EB%B6%88%ED%8E%B8%ED%95%9C%20%ED%8E%B8%EC%9D%98%EC%A0%90&field=title"),
            ("아몬드", "/search?q=%EC%95%84%EB%AA%AC%EB%93%9C&field=title"),
        ),
        "support": (
            "서울 지역 공공 전자도서관 보유 현황을 중심으로 확인합니다.",
            "교보, YES24, 북큐브 등 공급사별 경로를 구분해 보여줍니다.",
            "도서관 응답이 가능한 경우 대출 가능, 예약, 상태 정보 없음 같은 신호를 함께 표시합니다.",
        ),
        "faq": (
            ("전자책 전체를 검색하나요?", "아닙니다. Soulib은 서울 전자도서관에서 확인 가능한 전자책 보유 현황을 중심으로 검색합니다."),
            ("검색 결과에서 바로 읽을 수 있나요?", "책을 고른 뒤 연결된 도서관 또는 공급사 화면에서 로그인하고 대출 상태를 확인해야 합니다."),
            ("같은 책이 여러 개 나오면 어떻게 보나요?", "제목, 저자, 출판사를 함께 보고 내가 이용할 수 있는 도서관 결과를 먼저 확인하세요."),
            ("상태 정보 없음은 무슨 뜻인가요?", "도서관이나 공급사 응답이 느리거나 상태를 공개하지 않는 경우입니다. 링크를 열어 직접 확인할 수 있습니다."),
        ),
    },
    "digital-library-search": {
        "path": "/digital-library-search",
        "title": "전자도서관 검색 | 서울 전자도서관 공급사 경로 확인",
        "description": "교보 전자도서관, YES24 전자도서관, 북큐브 전자도서관 등 서울 전자도서관 공급사 경로를 책 제목으로 먼저 좁혀보세요.",
        "h1": "전자도서관 검색",
        "lead": "도서관마다 다른 전자책 공급사를 한 번에 훑고, 내가 이용할 수 있는 기관으로 이동합니다.",
        "placeholder": "책 제목 또는 저자 검색",
        "default_query": "",
        "examples": (
            ("역행자", "/search?q=%EC%97%AD%ED%96%89%EC%9E%90&field=title"),
            ("김초엽", "/search?q=%EA%B9%80%EC%B4%88%EC%97%BD&field=author"),
        ),
        "support": (
            "도서관별로 흩어진 전자책 보유처를 검색 결과에서 먼저 비교합니다.",
            "공급사 앱이 달라지는 경우를 상세 화면에서 확인할 수 있습니다.",
            "검색 결과가 적을 때는 제목 일부, 저자명, 출판사를 바꿔 다시 좁힐 수 있습니다.",
        ),
        "faq": (
            ("교보, YES24, 북큐브를 모두 지원하나요?", "지원 도서관에서 공개되는 범위 안에서 공급사별 결과를 모아 보여줍니다."),
            ("도서관 회원이 아니어도 검색할 수 있나요?", "검색은 가능하지만 대출은 각 도서관 회원 자격과 로그인 정책을 따릅니다."),
            ("예약 중인 책도 보이나요?", "확인 가능한 경우 예약 또는 대출 가능 상태를 표시합니다. 최종 상태는 기관 화면에서 한 번 더 확인하세요."),
            ("서울 밖 도서관도 포함되나요?", "현재 포지셔닝은 서울 전자도서관 중심입니다. 서울 외 기관은 기본 약속 범위로 두지 않습니다."),
        ),
    },
    "seoul-ebook-library-search": {
        "path": "/seoul-ebook-library-search",
        # Searched as "서울 전자책", "서울 전자책 도서관", "서울도서관 전자책" (inflow-gaps, 12-17).
        # 27곳 = the guides: 서울도서관, 서울시교육청, 25 districts (smoke_test checks the count).
        "title": "서울 전자책 무료로 빌려 보기 - 서울 전자도서관 27곳 한 번에 검색",
        "description": "서울 전자책은 서울도서관, 서울시교육청, 25개 구 전자도서관에서 무료로 빌릴 수 있습니다. 책 제목이나 저자로 27곳을 한 번에 찾고, 책이 있는 도서관과 확인 가능한 대출 상태를 함께 봅니다.",
        "h1": "서울 전자도서관 검색",
        "lead": "서울에서 이용할 수 있는 전자책을 책 제목으로 찾고, 보유 도서관과 공급사를 차분히 비교합니다.",
        "placeholder": "서울 전자도서관에서 찾을 책",
        "default_query": "",
        "examples": (
            ("세이노의 가르침", "/search?q=%EC%84%B8%EC%9D%B4%EB%85%B8%EC%9D%98%20%EA%B0%80%EB%A5%B4%EC%B9%A8&field=title"),
            ("정세랑", "/search?q=%EC%A0%95%EC%84%B8%EB%9E%91&field=author"),
        ),
        "support": (
            "서울도서관, 자치구 도서관, 교육청 계열 전자도서관 이용 흐름을 염두에 둡니다.",
            "책 상세 화면에서 도서관과 공급사 경로를 나누어 확인합니다.",
            "서울온, 도서관 회원증, 공급사 앱 준비가 필요한 경우 관련 안내 글로 이어집니다.",
        ),
        "faq": (
            ("서울도서관 공식 서비스인가요?", "아닙니다. Soulib은 서울 전자도서관 보유 경로를 찾기 쉽게 정리한 별도 검색 서비스입니다."),
            ("서울온만 있으면 바로 대출되나요?", "도서관마다 회원 자격과 전자책 이용 정책이 다릅니다. 서울온은 회원증 확인의 출발점으로 보면 됩니다."),
            ("어느 도서관을 먼저 보면 좋나요?", "이미 회원인 도서관, 거주지 자치구 도서관, 서울도서관 순서로 확인하면 시행착오가 줄어듭니다."),
            ("앱은 어떤 것을 설치해야 하나요?", "선택한 책이 연결되는 공급사에 따라 교보, YES24, 북큐브, See 같은 앱이 달라질 수 있습니다."),
        ),
    },
}

SEO_LANDING_FLOW = (
    ("책 검색", "제목이나 저자명으로 먼저 좁힙니다."),
    ("보유 도서관 확인", "내가 이용할 수 있는 도서관을 고릅니다."),
    ("기관 화면에서 대출", "연결된 화면에서 로그인과 상태를 확인합니다."),
    ("공급사 앱에서 열기", "안내되는 앱에서 대출한 책을 엽니다."),
)

SEO_LANDING_RELATED_LINKS = (
    ("서울 전자도서관에서 빌릴 수 있는 인기 전자책", "/books"),
    ("구별 전자도서관 가입·이용 방법", "/libraries"),
    ("서울 전자도서관에서 책 찾는 법", "/blog/seoul-ebook-library-search-guide"),
    ("전자도서관 검색 결과가 안 나올 때 확인할 것", "/blog/ebook-library-no-results-check"),
    ("서울 전자도서관을 처음 이용할 때 준비할 것", "/blog/seoul-on-library-guide"),
)


def _seo_landing_structured_data(page, canonical_url):
    return {
        "@context": "https://schema.org",
        "@type": "WebPage",
        "name": page["title"],
        "url": canonical_url,
        "description": page["description"],
        "isPartOf": {
            "@type": "WebSite",
            "name": "서울시 전자도서 통합검색",
            "url": _public_url("/"),
        },
        "potentialAction": {
            "@type": "SearchAction",
            "target": _public_url("/search?q={search_term_string}"),
            "query-input": "required name=search_term_string",
        },
    }


def _sitemap_stats():
    now = time.time()
    cached = SITEMAP_CACHE
    if cached["pages"] and (now - cached["ts"]) < SITEMAP_TTL_SEC:
        return cached["count"], cached["pages"]
    if not legacy_db_available():
        SITEMAP_CACHE.update({"ts": now, "count": 0, "pages": 0})
        return 0, 0
    try:
        conn = get_db_conn()
    except Exception as e:
        print(f"[db warning] sitemap book index unavailable: {e}")
        SITEMAP_CACHE.update({"ts": now, "count": 0, "pages": 0})
        return 0, 0
    try:
        cur = conn.execute("SELECT COUNT(*) AS count FROM books;")
        row = cur.fetchone()
        total = row["count"] if row and row.get("count") is not None else 0
    except Exception as e:
        print(f"[db warning] sitemap book index unavailable: {e}")
        total = 0
    finally:
        conn.close()
    pages = (total + SITEMAP_PAGE_SIZE - 1) // SITEMAP_PAGE_SIZE if total else 0
    SITEMAP_CACHE.update({"ts": now, "count": total, "pages": pages})
    return total, pages


def _sitemap_page_ids(page: int):
    now = time.time()
    cached = SITEMAP_PAGE_CACHE.get(page)
    if cached and (now - cached["ts"]) < SITEMAP_TTL_SEC:
        return cached["ids"]
    if not legacy_db_available():
        return []
    offset = (page - 1) * SITEMAP_PAGE_SIZE
    try:
        conn = get_db_conn()
    except Exception as e:
        print(f"[db warning] sitemap book page unavailable: {e}")
        return []
    try:
        cur = conn.execute(
            "SELECT id FROM books ORDER BY id LIMIT ? OFFSET ?",
            (SITEMAP_PAGE_SIZE, offset),
        )
        rows = cur.fetchall()
        ids = [r["id"] if isinstance(r, dict) else r[0] for r in rows]
    except Exception as e:
        print(f"[db warning] sitemap book page unavailable: {e}")
        ids = []
    finally:
        conn.close()
    SITEMAP_PAGE_CACHE[page] = {"ts": now, "ids": ids}
    return ids


def get_book_detail(book_id: int):
    conn = get_db_conn()
    try:
        cur = conn.execute(
            "SELECT id, title, author, publisher, image_url, isbn, merge_group_id, canonical_id, publisher_norm "
            "FROM books WHERE id=?",
            (book_id,),
        )
        book = cur.fetchone()
        if not book:
            return None
        merge_group_id = book.get("merge_group_id") if isinstance(book, dict) else book["merge_group_id"]
        canonical_id = book.get("canonical_id") if isinstance(book, dict) else book["canonical_id"]
        publisher_norm = book.get("publisher_norm") if isinstance(book, dict) else book["publisher_norm"]

        optional_cols = ["brcd", "ctts_dvsn_code", "ctgr_id", "sntn_auth_code", "goods_id", "content_id"]
        available = _get_holdings_columns(conn)
        selected_optional = [col for col in optional_cols if col in available]
        base_cols = ["library_code", "library", "provider", "platform", "image_url", "isbn"]
        columns_sql = ", ".join(base_cols + selected_optional)
        ids = []
        params = []
        if merge_group_id:
            where = "merge_group_id = ?"
            params.append(merge_group_id)
        elif canonical_id:
            where = "canonical_id = ?"
            params.append(canonical_id)
        else:
            where = "id = ?"
            params.append(book_id)
        if publisher_norm is None:
            where = f"{where} AND publisher_norm IS NULL"
        else:
            where = f"{where} AND publisher_norm = ?"
            params.append(publisher_norm)
        bcur = conn.execute(f"SELECT id FROM books WHERE {where}", params)
        ids = [r["id"] for r in bcur.fetchall()]
        if not ids:
            ids = [book_id]
        placeholders = ",".join("?" for _ in ids)
        hcur = conn.execute(
            f"SELECT {columns_sql} FROM holdings WHERE book_id IN ({placeholders})",
            ids,
        )
        holdings = [dict(r) for r in hcur.fetchall()]

        # Deduplicate by library_code, prefer rows with more identifiers.
        best_by_code = {}
        for h in holdings:
            lib_code = (h.get("library_code") or "").strip()
            score = 0
            for key in ("content_id", "goods_id", "brcd", "ctts_dvsn_code", "ctgr_id", "sntn_auth_code"):
                if (h.get(key) or "").strip():
                    score += 1
            prev = best_by_code.get(lib_code)
            if not prev or score > prev["score"]:
                best_by_code[lib_code] = {"score": score, "row": h}
        deduped_holdings = [v["row"] for v in best_by_code.values()]

        libraries = []
        for h in deduped_holdings:
            lib_code = (h.get("library_code") or "").strip()
            meta = LIB_META_BY_CODE.get(lib_code)
            if not meta:
                meta = {
                    "code": lib_code or None,
                    "name": h.get("library") or lib_code,
                    "short": LIBRARY_SHORT.get(lib_code, h.get("library") or lib_code),
                    "homepage_url": "#",
                    "platform_code": "Unknown",
                    "platform_label": "기타",
                    "service_type": "Unknown",
                }
            entry = dict(meta)
            entry["platform_code"] = h.get("platform") or entry.get("platform_code") or "Unknown"
            entry["image_url"] = h.get("image_url") or ""
            entry["isbn"] = h.get("isbn") or ""
            entry["brcd"] = h.get("brcd") or ""
            entry["ctts_dvsn_code"] = h.get("ctts_dvsn_code") or ""
            entry["ctgr_id"] = h.get("ctgr_id") or ""
            entry["sntn_auth_code"] = h.get("sntn_auth_code") or ""
            entry["goods_id"] = h.get("goods_id") or ""
            entry["content_id"] = h.get("content_id") or ""
            if entry["platform_code"] in {"Kyobo", "Kyobo_New"}:
                params = {
                    "cttsDvsnCode": entry["ctts_dvsn_code"],
                    "brcd": entry["brcd"],
                    "ctgrId": entry["ctgr_id"],
                }
                if entry["sntn_auth_code"]:
                    params["sntnAuthCode"] = entry["sntn_auth_code"]
                if all(params.values()):
                    entry["detail_url"] = build_kyobo_detail_url(lib_code, params)
            if lib_code == "dobong" and entry["brcd"]:
                entry["detail_url"] = (
                    "https://elib.dobong.kr/Kyobo_T3_Mobile/Phone/Main/Ebook_Detail.asp"
                    f"?type=EBOOK&barcode={entry['brcd']}&classCode=&keyWord=&product_cd=001"
                    "&kiduse_yn=N&borrowRadio=&sortType=1"
                )
            if entry["platform_code"] == "YES24" and entry["goods_id"]:
                base_url = yes24_base_url(lib_code)
                if base_url:
                    entry["detail_url"] = f"{base_url}/ebook/detail/?goods_id={entry['goods_id']}"
            if entry["platform_code"] == "Bookcube" and entry["content_id"]:
                base_url = bookcube_base_url(lib_code)
                if base_url:
                    entry["detail_url"] = f"{base_url}/FxLibrary/product/view/?num={entry['content_id']}&category=&category_type=book"
            if lib_code == "gangnam" and entry["content_id"]:
                base_url = bookcube_base_url(lib_code)
                if base_url:
                    entry["detail_url"] = f"{base_url}/elibbook/book_detail.asp?book_num={entry['content_id']}"
            if lib_code == "seoul" and entry["content_id"]:
                entry["detail_url"] = f"https://elib.seoul.go.kr/contents/detail?no={entry['content_id']}"
            if lib_code == "sen_owned" and entry["content_id"]:
                entry["detail_url"] = f"https://e-lib.sen.go.kr/contents/detail?no={entry['content_id']}&type=TY01"
            if lib_code == "sen_subs" and entry["content_id"]:
                entry["detail_url"] = f"https://e-lib.sen.go.kr/contents/detail?no={entry['content_id']}&type=TY02"
            if lib_code == "eunpyeong" and entry["content_id"]:
                entry["detail_url"] = (
                    "https://epbook.eplib.or.kr/ebookPlatform/home/detail.do"
                    f"?no={entry['content_id']}"
                )
            libraries.append(entry)

        def _entry_key(item):
            return (
                item.get("code") or item.get("name") or "",
                item.get("platform_code") or "Unknown",
                item.get("service_type") or "Unknown",
            )

        def _entry_score(item):
            score = 0
            platform = item.get("platform_code") or "Unknown"
            if platform in {"Kyobo", "Kyobo_New"}:
                score += 2 if item.get("brcd") else 0
                score += 1 if item.get("ctts_dvsn_code") else 0
                score += 1 if item.get("ctgr_id") else 0
            elif platform == "YES24":
                score += 2 if item.get("goods_id") else 0
            else:
                score += 2 if item.get("content_id") else 0
            score += 1 if item.get("image_url") else 0
            score += 1 if item.get("isbn") else 0
            score += 1 if item.get("detail_url") else 0
            return score

        deduped = {}
        for item in libraries:
            key = _entry_key(item)
            prev = deduped.get(key)
            if not prev or _entry_score(item) > _entry_score(prev):
                deduped[key] = item
        libraries = [item for item in deduped.values() if _entry_score(item) > 0]

        kyobo_count = 0
        yes24_count = 0
        other_count = 0
        for item in libraries:
            platform = item.get("platform_code") or "Unknown"
            if platform in {"Kyobo", "Kyobo_New"}:
                kyobo_count += 1
            elif platform == "YES24":
                yes24_count += 1
            else:
                other_count += 1

        return {
            "id": book["id"],
            "title": clean_display_title(book["title"] or ""),
            "author": book["author"] or "",
            "publisher": book["publisher"] or "",
            "image_url": book["image_url"] or "",
            "isbn": book["isbn"] or "",
            "libraries": libraries,
            "counts": {
                "kyobo": kyobo_count,
                "yes24": yes24_count,
                "other": other_count,
                "total": len(libraries),
            },
        }
    finally:
        conn.close()


def get_book_meta(book_id: int):
    conn = get_db_conn()
    try:
        cur = conn.execute(
            "SELECT id, title, author, publisher, image_url, isbn FROM books WHERE id=?",
            (book_id,),
        )
        book = cur.fetchone()
        if not book:
            return None
        return {
            "id": book["id"],
            "title": clean_display_title(book["title"] or ""),
            "author": book["author"] or "",
            "publisher": book["publisher"] or "",
            "image_url": book["image_url"] or "",
            "isbn": book["isbn"] or "",
            "libraries": [],
            "counts": {"kyobo": 0, "yes24": 0, "other": 0, "total": 0},
        }
    finally:
        conn.close()


LIB_NAME_LOOKUP = {}
for code, info in LIBRARIES.items():
    lib_name = info["library_name"]
    short = LIBRARY_SHORT.get(code, lib_name)
    platform_code = info.get("platform", "Unknown")
    platform_label = PLATFORM_LABELS.get(platform_code, "기타")
    LIB_NAME_LOOKUP[lib_name] = {"short": short, "platform_code": platform_code, "platform_label": platform_label}

LIB_META_BY_CODE = {}
for code, info in LIBRARIES.items():
    lib_name = info["library_name"]
    platform_code = info.get("platform", "Unknown")
    LIB_META_BY_CODE[code] = {
        "code": code,
        "name": lib_name,
        "short": LIBRARY_SHORT.get(code, lib_name),
        "homepage_url": info.get("homepage_url", "#"),
        "content_path": info.get("content_path", ""),
        "platform_code": platform_code,
        "platform_label": PLATFORM_LABELS.get(platform_code, "기타"),
        "service_type": info.get("service_type", "Unknown"),
    }


LIB_SHORT_TO_CODES = {}
for code, info in LIBRARIES.items():
    short = LIBRARY_SHORT.get(code, info.get("library_name") or code)
    LIB_SHORT_TO_CODES.setdefault(short, set()).add(code)
LIB_SHORT_TO_CODES = {k: sorted(v) for k, v in LIB_SHORT_TO_CODES.items()}

PROVIDER_LABEL_TO_PLATFORMS = {}
for code, label in PLATFORM_LABELS.items():
    if code in {"Kyobo", "Kyobo_New"}:
        label = "교보"
    if code == "Bookcube":
        label = "기타"
    if code == "Aladin":
        label = "알라딘"
    PROVIDER_LABEL_TO_PLATFORMS.setdefault(label, set()).add(code)
if "기타" not in PROVIDER_LABEL_TO_PLATFORMS:
    PROVIDER_LABEL_TO_PLATFORMS["기타"] = {"FxLibrary", "Mixed", "Unknown"}


@app.route('/')
def index():
    canonical_url = _public_url("/")
    # '전자책 검색'(구글 2면 맨 위, 12-17)과 '무료 대출'을 앞에 두고, 이미 1면인
    # '전자도서관 통합검색'·'전자도서관 검색'은 뒤에 남긴다. 화면 제목(h1)과 구조화 데이터의
    # 서비스명 '서울시 전자도서 통합검색'(구글 AI 개요가 이 이름으로 추천)은 그대로 둔다.
    # 12-31 무렵 두 검색어가 2위 넘게 떨어지면 옛 제목으로 되돌린다(seo-win-plan, 성장팀).
    meta_title = "전자책 검색·무료 대출 - 서울 전자도서관 통합검색 | Soulib"
    meta_description = (
        "서울 전자도서관 27곳의 전자책을 한 번에 검색하고, 무료로 빌릴 수 있는 도서관을 보여 줍니다. "
        "서울도서관에서 대출 중인 책도 구 전자도서관에서 빌릴 수 있는지 바로 확인하세요."
    )
    return render_template(
        "index.html",
        show_topbar=False,
        topbar_desc="",
        active_tab="home",
        canonical_url=canonical_url,
        meta_title=meta_title,
        meta_description=meta_description,
        og_title=meta_title,
        og_description=meta_description,
        og_url=canonical_url,
        structured_data=_home_structured_data(canonical_url),
        home_guides=home_guides(),
    )


@app.route('/search')



def search_page():
    canonical_url = _public_url("/search")
    meta_title = "검색 - 서울시 전자도서 통합검색"
    meta_description = (
        "책 제목이나 저자로 전자도서관 보유 현황을 실시간 검색하세요. "
        "교보, YES24, 북큐브, 부커스 등 서울 전자도서관의 전자책과 확인 가능한 대출 상태를 함께 봅니다."
    )
    return render_template(
        "search.html",
        library_count=len(LIBRARIES),
        book_count=None,
        lib_url_map={},
        show_topbar=False,
        topbar_desc="",
        active_tab="search",
        canonical_url=canonical_url,
        meta_title=meta_title,
        meta_description=meta_description,
        og_title=meta_title,
        og_description=meta_description,
        og_url=canonical_url,
        # An empty search box and every result view (?q=, &loan=1) are not pages to land on
        # from a search engine: keep them out of the index but let links be followed (GSC 12-16).
        robots_meta="noindex,follow",
    )


@app.route("/ebook-search")
@app.route("/digital-library-search")
@app.route("/seoul-ebook-library-search")
def seo_landing_page():
    slug = request.path.strip("/")
    page = SEO_LANDING_PAGES.get(slug)
    if not page:
        abort(404)

    canonical_url = _public_url(page["path"])
    return render_template(
        "seo_landing.html",
        page=page,
        flow=SEO_LANDING_FLOW,
        related_links=SEO_LANDING_RELATED_LINKS,
        show_topbar=False,
        topbar_desc="",
        active_tab="home",
        canonical_url=canonical_url,
        meta_title=page["title"],
        meta_description=page["description"],
        og_title=page["title"],
        og_description=page["description"],
        og_url=canonical_url,
        structured_data=_seo_landing_structured_data(page, canonical_url),
    )


# 더보기 (design phase 2, 12-17): one list drives the page; a new menu is one more row here.
# `item` is the value sent with more_item_click. Rows need a real page: 서비스 소개 and
# 개인정보 처리방침 come back when /about and /privacy exist.
MORE_MENU = (
    ("처음이라면", (
        {"item": "how_to", "label": "전자도서관 이용 방법", "note": "가입부터 앱에서 읽기까지", "href": "/digital-library-search"},
        {"item": "libraries", "label": "우리 구 전자도서관 가입 방법", "note": "25개 구와 서울도서관·교육청", "href": "/libraries"},
    )),
    ("읽을거리", (
        {"item": "blog", "label": "블로그", "note": "주제별 전자책 추천", "href": "/blog"},
        {"item": "books", "label": "많이 찾는 전자책", "note": "서울 전자도서관에 많이 있는 책", "href": "/books"},
    )),
    ("도움", (
        {"item": "reports", "label": "오류 신고", "note": "검색이 안 되거나 정보가 틀릴 때", "href": "/reports"},
    )),
)


@app.route("/more")
def more_page():
    meta_title = "더보기 | Soulib"
    meta_description = "전자도서관 이용 방법, 우리 구 전자도서관 가입 방법, 블로그, 많이 찾는 전자책, 오류 신고."
    return render_template(
        "more.html",
        menu=MORE_MENU,
        show_topbar=False,
        topbar_desc="",
        active_tab="more",
        canonical_url="",
        meta_title=meta_title,
        meta_description=meta_description,
        og_title=meta_title,
        og_description=meta_description,
        og_url=_public_url("/more"),
        robots_meta="noindex,follow",
    )


@app.route("/ops/onboarding-preview")
def onboarding_preview_page():
    meta_title = "온보딩 미리보기 - 서울시 전자도서 통합검색"
    meta_description = "운영자 확인용 Soulib 시작하기 화면입니다."
    return render_template(
        "onboarding_preview.html",
        show_topbar=False,
        topbar_desc="",
        active_tab="",
        canonical_url="",
        meta_title=meta_title,
        meta_description=meta_description,
        og_title=meta_title,
        og_description=meta_description,
        og_url=_public_url("/ops/onboarding-preview"),
        robots_meta="noindex,nofollow",
    )


@app.route("/ops/onboarding-placement-preview")
def onboarding_placement_preview_page():
    meta_title = "온보딩 위치 시뮬레이션 - 서울시 전자도서 통합검색"
    meta_description = "운영자 확인용 Soulib 온보딩 진입 위치 시뮬레이션입니다."
    return render_template(
        "onboarding_placement_preview.html",
        show_topbar=False,
        topbar_desc="",
        active_tab="",
        canonical_url="",
        meta_title=meta_title,
        meta_description=meta_description,
        og_title=meta_title,
        og_description=meta_description,
        og_url=_public_url("/ops/onboarding-placement-preview"),
        robots_meta="noindex,nofollow",
    )


@app.route("/blog/category/<topic>")
def blog_topic_page(topic):
    topic = re.sub(r"[^0-9A-Za-z_-]", "", topic or "")
    if topic not in {item["slug"] for item in get_blog_categories([])}:
        abort(404)
    return blog_page(path_topic=topic)


@app.route("/blog")
def blog_page(path_topic=""):
    legacy_category = re.sub(r"[^0-9A-Za-z_-]", "", request.args.get("category") or "")
    if legacy_category and not path_topic:
        # Old ?category= links: topics moved to /blog/category/<topic> (2026-12-08).
        if legacy_category == "library":
            legacy_category = "guide"
        if legacy_category in {item["slug"] for item in get_blog_categories([])}:
            return redirect(f"/blog/category/{legacy_category}", code=301)
    all_posts = get_blog_posts()
    categories = get_blog_categories(all_posts)
    category_slugs = {category["slug"] for category in categories}
    active_category = path_topic
    show_all_books = legacy_category == "recommendations" and not path_topic
    if active_category not in category_slugs:
        active_category = ""
    active_category_info = next((category for category in categories if category["slug"] == active_category), None)
    blog_query = " ".join((request.args.get("blog_q") or "").split())[:80]
    query_norm = blog_query.casefold()
    posts = []
    for post in all_posts:
        if active_category and post.get("topic") != active_category:
            continue
        if show_all_books and post.get("category_slug") != "recommendations":
            continue
        haystack = " ".join(
            [
                post.get("title") or "",
                post.get("description") or "",
                post.get("category") or "",
                re.sub(r"<[^>]+>", " ", post.get("html") or ""),
            ]
        ).casefold()
        # Tags became spaces above; one space between words, as in the query.
        haystack = " ".join(haystack.split())
        if query_norm and query_norm not in haystack:
            continue
        posts.append(post)
    return render_template(
        "blog.html",
        posts=posts,
        categories=categories,
        blog_query=blog_query,
        active_category_info=active_category_info,
        show_all_books=show_all_books,
        show_topbar=False,
        topbar_desc="",
        active_tab="blog",
        canonical_url=_public_url(f"/blog/category/{active_category}" if active_category else "/blog"),
        meta_title=(
            f"{active_category_info['meta_title']} - Soulib 블로그"
            if active_category_info
            else "Soulib 블로그 - 전자책 검색과 도서관 이용 가이드"
        ),
        meta_description=(
            f"{active_category_info['description']}. 서울 공공 전자도서관에서 빌릴 수 있는 책으로 골랐습니다."
            if active_category_info and active_category != "guide"
            else "Soulib 이용 안내와 서울시 전자도서관에서 찾아볼 만한 책 추천을 정리합니다."
        ),
    )


def _blog_post_response(post, comment_error="", saved_comment=None, status_code=200):
    comments = []
    comments_unavailable = False
    comments_notice = ""
    blog_posts = get_blog_posts()
    categories = get_blog_categories(blog_posts)
    related_posts = [
        item
        for item in blog_posts
        if item.get("slug") != post.get("slug") and item.get("topic") == post.get("topic")
    ][:2]
    if len(related_posts) < 2:
        related_posts.extend(
            item
            for item in blog_posts
            if item.get("slug") != post.get("slug") and item not in related_posts
        )
    related_posts = related_posts[:2]
    try:
        comments = get_blog_comments(post["slug"])
    except Exception as exc:
        comments_unavailable = True
        comments_notice = "댓글 목록을 잠시 불러오지 못했어요."
        print(f"[blog comment warning] list unavailable for {post['slug']}: {exc}")

    if saved_comment:
        saved_id = saved_comment.get("id")
        comments = [
            saved_comment,
            *[comment for comment in comments if comment.get("id") != saved_id],
        ]

    return render_template(
        "blog_post.html",
        post=post,
        categories=categories,
        blog_query="",
        active_blog_category="",
        active_category_title="",
        active_category_info=None,
        related_posts=related_posts,
        guide_links=home_guides() if post.get("category_slug") == "guide" else [],
        comments=comments,
        comments_unavailable=comments_unavailable,
        comments_notice=comments_notice,
        comment_error=comment_error,
        saved_comment=saved_comment,
        show_topbar=False,
        topbar_desc="",
        active_tab="blog",
        canonical_url=_public_url(f"/blog/{post['slug']}"),
        og_url=_public_url(f"/blog/{post['slug']}"),
        meta_title=f"{post['title']} - Soulib 블로그",
        meta_description=post.get("description") or "",
        og_title=f"{post['title']} - Soulib 블로그",
        og_description=post.get("description") or "",
    ), status_code


# Deleted posts whose question another post answers with the same books or steps (2026-12-12).
# Only these move with a 301; other deleted posts return a plain 404 (no soft-404 redirects).
BLOG_SLUG_REDIRECTS = {
    "rainy-weekend-page-turner-ebook-recommendations": "commute-mystery-ebook-recommendations",
    "ebook-search-guide": "seoul-ebook-library-search-guide",
}


@app.route("/blog/<slug>", methods=["GET", "POST"])
def blog_post_page(slug):
    if slug in BLOG_SLUG_REDIRECTS:
        return redirect(f"/blog/{BLOG_SLUG_REDIRECTS[slug]}", code=301)
    post = get_blog_post(slug)
    if not post:
        abort(404)
    if request.method == "POST":
        if (request.form.get("website") or "").strip():
            return redirect(url_for("blog_post_page", slug=post["slug"]))
        author = request.form.get("author") or ""
        message = request.form.get("message") or ""
        try:
            comment = create_blog_comment(
                post["slug"],
                post["title"],
                author,
                message,
            )
            return _blog_post_response(post, saved_comment=comment, status_code=201)
        except ValueError as exc:
            return _blog_post_response(post, comment_error=str(exc), status_code=400)
        except Exception as exc:
            print(f"[blog comment error] create failed for {post['slug']}: {exc}")
            return _blog_post_response(
                post,
                comment_error="댓글을 저장하지 못했어요. 잠시 후 다시 시도해 주세요.",
                status_code=500,
            )
    return _blog_post_response(post)


@app.route("/discover")
def discover_page():
    return redirect(url_for("blog_page"), code=301)


def _holding_count(snapshot):
    """Distinct library codes, matching the live search's '도서관 N곳'."""
    snapshot = snapshot or {}
    return int(snapshot.get("holding_count") or snapshot.get("library_count") or 0)


def _snapshot_view(seo_book):
    """Group the verified holding snapshot by district guide for server rendering."""
    snapshot = seo_book.get("snapshot") or {}
    guides = {guide["key"]: guide for guide in get_library_guides()}
    places = {}
    for lib in snapshot.get("libraries") or []:
        key = library_guide_key(lib.get("code"))
        guide = guides.get(key)
        if not guide:
            continue
        place = places.setdefault(
            key,
            {"key": key, "area": guide["area"], "kinds": set(), "providers": set()},
        )
        place["kinds"].add("구독형" if lib.get("service_type") == "Subscription" else "소장형")
        if lib.get("provider"):
            place["providers"].add(lib["provider"])
    ordered = [guides_key for guides_key in guides if guides_key in places]
    rows = []
    for key in ordered:
        place = places[key]
        rows.append(
            {
                "key": key,
                "area": place["area"],
                "kinds": "·".join(sorted(place["kinds"], key=lambda kind: kind != "소장형")),
            }
        )
    return {
        "places": rows,
        "count": _holding_count(snapshot),
        "checked_at": snapshot.get("checked_at") or "",
        "image_url": snapshot.get("image_url") or "",
    }


# Book page holdings block (growth test, candidate 1). Half of the book pages,
# picked by a hash of the address, show the recorded holdings as text on the
# first screen; the other half stay as they were so the effect can be measured.
HOLDINGS_MAX_AGE_DAYS = 45
HOLDINGS_SUMMARY_NAMES = 5
HOLDINGS_APPS_PER_PLACE = 2
HOLDINGS_CITY_WIDE = ("seoul", "sen")  # guide keys that are not districts
_KST = timezone(timedelta(hours=9))
_HOLDINGS_APP_NAMES = (
    ("교보", "교보문고"),
    ("YES24", "YES24"),
    ("예스24", "YES24"),
    ("알라딘", "알라딘"),
    ("북큐브", "북큐브"),
    ("OPMS", "웅진OPMS"),
    ("웅진북센", "웅진북센"),
    ("인터파크", "인터파크"),
    ("우리전자책", "우리전자책"),
    ("북레일", "북레일"),
)


def _holdings_today():
    return datetime.now(_KST).date()


def book_holdings_group(slug):
    """'A' or 'B', fixed per book address."""
    return "A" if hashlib.sha256(str(slug).encode("utf-8")).digest()[0] % 2 == 0 else "B"


def _holdings_app_name(provider):
    raw = str(provider or "").strip()
    for needle, name in _HOLDINGS_APP_NAMES:
        if needle.lower() in raw.lower():
            return name
    return ""


def _holdings_place_name(area):
    area = str(area or "")
    return area[:-1] if area.endswith("구") and len(area) > 2 else area


def _holdings_checked_date(checked_at, today=None):
    """The record date, or None when missing or older than HOLDINGS_MAX_AGE_DAYS."""
    try:
        checked = date.fromisoformat(str(checked_at or "")[:10])
    except ValueError:
        return None
    today = today or _holdings_today()
    if (today - checked).days > HOLDINGS_MAX_AGE_DAYS:
        return None
    return checked


def _holdings_view(seo_book, today=None):
    """Places in guide order with their app names, for the first-screen block.
    Districts are counted as '구' (the page title counts libraries as '곳'),
    and the city-wide libraries are named."""
    snapshot = seo_book.get("snapshot") or {}
    checked = _holdings_checked_date(snapshot.get("checked_at"), today)
    if checked is None:
        return None
    guides = {guide["key"]: guide for guide in get_library_guides()}
    places = {}
    for lib in snapshot.get("libraries") or []:
        key = library_guide_key(lib.get("code"))
        if key not in guides:
            continue
        place = places.setdefault(key, {"apps": [], "subscription": False})
        if lib.get("service_type") == "Subscription":
            place["subscription"] = True
            continue
        app_name = _holdings_app_name(lib.get("provider"))
        if app_name and app_name not in place["apps"]:
            place["apps"].append(app_name)
    rows = []
    for key in guides:
        if key not in places:
            continue
        place = places[key]
        apps = sorted(place["apps"], key=lambda name: (name != "교보문고", name != "YES24"))[:HOLDINGS_APPS_PER_PLACE]
        if place["subscription"]:
            apps.append("구독형")
        name = _holdings_place_name(guides[key]["area"])
        rows.append({"name": name, "label": " ".join([name, "·".join(apps)]) if apps else name,
                     "district": key not in HOLDINGS_CITY_WIDE})
    if not rows:
        return None
    districts = sum(1 for row in rows if row["district"])
    city_wide = [row["name"] for row in rows if not row["district"]]
    return {
        "districts": districts,
        "holders": _holdings_holders(districts, city_wide),
        "date_label": f"{checked.month}월 {checked.day}일",
        "places": rows,
    }


def _holdings_holders(districts, city_wide):
    """'서울 15개 구 전자도서관', '서울 15개 구와 서울도서관·서울시교육청' and the like."""
    others = "·".join(city_wide)
    if not districts:
        return others
    if not others:
        return f"서울 {districts}개 구 전자도서관"
    return f"서울 {districts}개 구와 {others}"


def _holdings_summary(title, holdings):
    places = holdings["places"]
    shown = places[:HOLDINGS_SUMMARY_NAMES]
    rest_districts = sum(1 for place in places[HOLDINGS_SUMMARY_NAMES:] if place["district"])
    if rest_districts:
        rest_city_wide = [place["name"] for place in places[HOLDINGS_SUMMARY_NAMES:] if not place["district"]]
        tail = f"외 {rest_districts}개 구"
        if rest_city_wide:
            tail += f"와 {'·'.join(rest_city_wide)}"
        listed = f"{', '.join(place['name'] for place in shown)} {tail}"
    else:
        listed = ", ".join(place["name"] for place in places)
    return (
        f"{title} 전자책은 {holdings['holders']}에 있습니다. "
        f"{listed}({holdings['date_label']} 확인). 도서관마다 지금 대출 가능한지 볼 수 있습니다."
    )


@app.route("/books")
def seo_books_index():
    books = [book for book in get_seo_books() if book.get("snapshot")]
    books.sort(key=lambda book: -_holding_count(book.get("snapshot")))
    per_page = 120
    total = len(books)
    pages = max(1, (total + per_page - 1) // per_page)
    try:
        page = int(request.args.get("page") or 1)
    except ValueError:
        page = 1
    if page < 1 or page > pages:
        abort(404)
    page_books = books[(page - 1) * per_page: page * per_page]
    canonical_url = _public_url("/books" if page == 1 else f"/books?page={page}")
    meta_title = "서울 전자도서관에서 빌릴 수 있는 인기 전자책 | Soulib"
    meta_description = "서울 공공 전자도서관이 실제로 소장한 인기 전자책을 모았습니다. 책마다 보유 도서관과 지금 대출 가능한지 확인할 수 있어요."
    return render_template(
        "seo_books_index.html",
        books=page_books,
        total=total,
        page=page,
        pages=pages,
        guides=get_library_guides(),
        checked_at=catalog_generated_at(),
        show_topbar=False,
        topbar_desc="",
        active_tab="home",
        canonical_url=canonical_url,
        meta_title=meta_title,
        meta_description=meta_description,
        og_title=meta_title,
        og_description=meta_description,
        og_url=canonical_url,
    )


@app.route("/books/<slug>")
def seo_book_page(slug):
    seo_book = get_seo_book_by_slug(slug)
    if not seo_book:
        abort(404)

    canonical_url = _public_url(f"/books/{slug}")
    snapshot_view = _snapshot_view(seo_book)
    page_title = seo_book.get("link_title") or seo_book["title"]
    target = {
        "title": page_title,
        "author": seo_book.get("author") or "",
        "publisher": seo_book.get("publisher") or "",
    }
    book = {
        **target,
        "image_url": snapshot_view["image_url"],
        "counts": {"kyobo": 0, "yes24": 0, "other": 0, "total": 0},
        "libraries": [],
        "library_groups": [],
        "counts_partial": True,
    }
    detail_hydrate_url = _seo_book_live_detail_url(seo_book)
    book_story = get_book_story(slug)
    try:
        book_posts, blog_related = _blog_links_for_book(seo_book)
        related_books = _related_for_book(seo_book, blog_related)
    except Exception as exc:  # extras only; the page and live library list must still render
        print(f"[seo book extras skipped] {exc}")
        book_posts, blog_related, related_books = [], [], []
    holdings = None
    if book_holdings_group(slug) == "A":
        holdings = _holdings_view(seo_book)
    # The libraries' book is in another language ('삼총사 / The Three Musketeers (영문판)'): the
    # title line, the tab title and the summary say so (12-29). Korean editions stay as they are.
    edition = foreign_edition((seo_book.get("snapshot") or {}).get("matched_title"))
    named_title = f"{page_title} {edition}" if edition else page_title
    if edition:
        seo_book = {**seo_book, "summary": _catalog_summary(named_title, seo_book.get("snapshot") or {})}
    meta_description = seo_book["summary"]
    if holdings:
        meta_description = _holdings_summary(named_title, holdings)
    if book_story:
        first = re.sub(r"\s+", " ", book_story["text"]).strip()
        meta_description = (first[:150].rsplit(" ", 1)[0] + "…") if len(first) > 150 else first
    if snapshot_view["count"]:
        meta_title = f"{named_title} 전자책 무료 대출 - 서울 전자도서관 {snapshot_view['count']}곳 소장"
    else:
        meta_title = f"{named_title} 전자도서관 검색 - 서울 전자도서관 통합검색"
    return render_template(
        "live_book.html",
        book=book,
        book_edition=edition,
        seo_book=seo_book,
        snapshot_view=snapshot_view,
        holdings=holdings,
        related_books=related_books,
        related_from_posts=bool(blog_related),
        book_story=book_story,
        book_posts=book_posts,
        error=None,
        detail_hydrate_url=detail_hydrate_url,
        show_topbar=False,
        topbar_desc="",
        active_tab="search",
        canonical_url=canonical_url,
        meta_title=meta_title,
        meta_description=meta_description,
        og_title=meta_title,
        og_description=meta_description,
        og_url=canonical_url,
        og_image=snapshot_view["image_url"] or None,
        structured_data=_seo_book_structured_data(seo_book, canonical_url),
    )


def _blog_links_for_book(seo_book, post_limit=3, related_limit=8):
    """Posts that featured this book, and the other books those same posts recommended."""
    posts = []
    related = []
    seen = {seo_book["slug"]}
    for post in get_blog_posts():
        mentioned = post.get("books") or []
        own = None
        for entry in mentioned:
            match = find_seo_book(entry.get("title"), entry.get("author"))
            if match and match["slug"] == seo_book["slug"]:
                own = entry
                break
        if not own:
            continue
        if len(posts) < post_limit:
            posts.append({"slug": post["slug"], "title": post["title"], "date_label": post.get("date_label") or "", "anchor": own.get("anchor") or ""})
        for entry in mentioned:
            if entry is own or len(related) >= related_limit:
                continue
            match = find_seo_book(entry.get("title"), entry.get("author"))
            key = match["slug"] if match else f"title:{entry.get('title')}"
            if key in seen:
                continue
            seen.add(key)
            if match:
                cover = (match.get("snapshot") or {}).get("image_url") or entry.get("cover") or ""
                href = f"/books/{quote(match['slug'])}"
            else:
                cover = entry.get("cover") or ""
                href = f"/blog/{post['slug']}#{entry.get('anchor') or ''}"
            related.append({"href": href, "title": entry.get("title") or "", "author": entry.get("author") or "", "cover": cover})
    return posts, related


def _related_for_book(seo_book, blog_related, limit=8):
    """Books from the same blog posts first, then the same author. No filler beyond that."""
    related = list(blog_related[:limit])
    seen_titles = {item["title"] for item in related} | {seo_book["title"]}
    for other in get_related_seo_books(seo_book, limit=limit, same_author_only=True):
        if len(related) >= limit or other["title"] in seen_titles:
            continue
        seen_titles.add(other["title"])
        related.append(
            {
                "href": f"/books/{quote(other['slug'])}",
                "title": other.get("link_title") or other["title"],
                "author": other.get("author") or "",
                "cover": (other.get("snapshot") or {}).get("image_url") or "",
            }
        )
    return related


def _guide_books(guide, limit=24):
    """The guide's own share of the catalog (guide_books.pick_books) and how many books its
    libraries hold in all."""
    books = get_seo_books()
    guides = get_library_guides()
    signature = (catalog_generated_at(), tuple(book["slug"] for book in books),
                 tuple((item["key"], tuple(item["codes"])) for item in guides))
    picks = guide_books.guide_picks(guides, books, signature).get(guide["key"])
    if picks is None:  # a guide outside the list (tests): its most-held books
        picks = guide_books.guide_holdings(guide, books)
    return picks[:limit], len(guide_books.guide_holdings(guide, books))


GUIDE_LIVE_CHECK_BOOKS = 8  # books whose status the page asks again once it opens


def _guide_book_list(guide, record, limit=24):
    """Books for the guide page plus what the daily record says about each.

    Each item is a copy of the catalog book with "guide_state" ("available" or
    "loaned" as the record said, None when the record does not have the book) and,
    for those of the first GUIDE_LIVE_CHECK_BOOKS with a state and a known book number,
    "guide_status_lib" for asking its status again. When the record knows fewer than
    half of the books, no book carries a state or a book number."""
    usual, total = _guide_books(guide, limit=limit)
    if not record:
        return [dict(book, guide_state=None, guide_status_lib=None) for book in usual], total
    # Only the guide's own picks: a record made before the picks changed adds nothing else.
    picks = {book["slug"]: book for book in _guide_books(guide, limit=guide_books.PICK_LIMIT)[0]}
    by_slug = {slug: picks[slug] for slug in record["order"] if slug in picks}
    books = []
    for index, book in enumerate(guide_availability.order_books(record, by_slug, usual, limit=limit)):
        state = record["status"].get(book.get("slug"))
        state = state if state in ("available", "loaned") else None
        # Asked again only where the record already put a mark, so the page's own
        # check never marks a card the record left blank.
        lib = record["ids"].get(book.get("slug")) if index < GUIDE_LIVE_CHECK_BOOKS and state else None
        books.append(dict(book, guide_state=state, guide_status_lib=lib))
    # A record that knows fewer than half of the page's books (made before the list
    # changed) would mark only a few cards: the page then shows no marks at all.
    if sum(1 for book in books if book["guide_state"]) * 2 < len(books):
        return [dict(book, guide_state=None, guide_status_lib=None) for book in usual], total
    return books, total


@app.route("/libraries")
def library_guides_index():
    canonical_url = _public_url("/libraries")
    guides = get_library_guides()
    compare_rows = []
    for item in guides:
        try:
            summary = loan_summary(item.get("loan_limit"))
        except Exception:  # comparison is extra; the guide list must still render
            summary = {"count": "", "days": "", "renew": ""}
        compare_rows.append({"guide": item, **summary})
    try:
        app_groups = guides_by_app(guides)
    except Exception:
        app_groups = []
    meta_title, meta_description = _guide_index_meta(compare_rows)
    # The screen list starts in 많이 빌리는 순 (권수, 기간, 가나다); the page script only reorders it.
    def _number(text):
        digits = re.match(r"\d+", text or "")
        return int(digits.group(0)) if digits else -1
    for row in compare_rows:
        row["count_n"], row["days_n"] = _number(row["count"]), _number(row["days"])
    list_rows = sorted(compare_rows, key=lambda row: (-row["count_n"], -row["days_n"], row["guide"]["area"]))
    # The home page's daily book list (home_links.home_books, the growth team's pick) moved here
    # in design phase 2: real links that help Google find book pages, under the library list.
    # Without a fresh morning record (older than 48 hours) the list is the most-held books, so its
    # title drops '오늘'.
    try:
        today_books, books_fresh = daily_books()
    except Exception:  # the list is extra; the guide list must still render
        today_books, books_fresh = [], False
    return render_template(
        "library_guides.html",
        guides=guides,
        today_books=today_books,
        today_books_title="오늘 빌리기 좋은 전자책" if books_fresh else "빌리기 좋은 전자책",
        compare_rows=list_rows,
        app_groups=app_groups,
        grid_guides=home_guides(),
        guide=None,
        show_topbar=False,
        topbar_desc="",
        active_tab="home",
        canonical_url=canonical_url,
        meta_title=meta_title,
        meta_description=meta_description,
        og_title=meta_title,
        og_description=meta_description,
        og_url=canonical_url,
    )


_GUIDE_INTERNAL_PLATFORM_LABELS = {"자체 플랫폼", "여러 공급사", ""}


def _guide_index_meta(compare_rows):
    """Comparison page title/description. Numbers come from the table's own rows
    (loan_summary of the official notices); without them the plain wording stays."""
    by_key = {row["guide"]["key"]: row for row in compare_rows}
    total = len(compare_rows)
    districts = sum(1 for key in by_key if key not in {"seoul", "sen"})
    examples = []
    for key, label in (("seoul", "서울도서관"), ("sen", "서울시교육청"), ("gangnam", "강남구")):
        row = by_key.get(key) or {}
        if not (row.get("count") and row.get("days")):
            examples = []
            break
        examples.append(f"{label} {row['count']}·{row['days']}")
    if total and "seoul" in by_key and "sen" in by_key:
        title = f"서울 도서관 전자책 대출 {total}곳 비교 - 권수·기간·가입 방법 | Soulib"
    else:
        title = "서울 전자도서관 비교 - 구별 대출 권수·기간·전자책 앱 한눈에 | Soulib"
    if examples and total:
        description = (
            f"{', '.join(examples)}처럼 {total}곳의 대출 권수, 기간, 연장 여부, 읽는 앱을 한 표로 정리했습니다."
            " 도서관을 누르면 이용 자격과 가입 방법이 나옵니다."
        )
    else:
        description = (
            "서울 25개 구와 서울도서관, 서울시교육청 전자도서관의 대출 권수, 대출 기간, 연장 여부, "
            "읽는 앱을 한 표로 비교했습니다."
        )
    return title, description


# Reader app names in the research file, shortened to the brand people search for.
# Audiobook-only apps are left out of the title.
_GUIDE_APP_BRANDS = (
    ("교보", "교보문고"), ("예스24", "YES24"), ("yes24", "YES24"), ("북큐브", "북큐브"),
    ("부커스", "부커스"), ("리브로피아", "리브로피아"), ("웅진북센", "웅진북센"), ("알라딘", "알라딘"),
    ("우리전자책", "우리전자책"),
)
_GUIDE_AUDIO_ONLY_APPS = ("오디언",)


def _guide_app_brands(guide):
    brands = []
    for app_name in guide.get("apps") or []:
        lowered = app_name.lower()
        if any(word in app_name for word in _GUIDE_AUDIO_ONLY_APPS):
            continue
        brand = next((label for needle, label in _GUIDE_APP_BRANDS if needle in lowered), app_name.strip())
        if brand and brand not in brands:
            brands.append(brand)
    if not brands:
        brands = [p for p in guide.get("platforms") or [] if p not in _GUIDE_INTERNAL_PLATFORM_LABELS]
    return brands[:2]


def _guide_offers_subscription(guide):
    """구독형 e-books at this place: in search (config) or in the official notice."""
    return bool(guide.get("has_subscription") or (guide.get("subscription_note") or "").strip())


def _first_sentence(text):
    text = (text or "").strip()
    if not text:
        return ""
    first = re.split(r"(?<=[.])\s+", text)[0].strip()
    return first if first.endswith(".") else f"{first}."


def _guide_meta(guide):
    """Search title and description for one guide page, from the official-notice facts.

    Title: "{구} 전자도서관 이용방법 - 대출 N권·D일, {앱} 앱 | Soulib" when the notice gives
    both numbers (and no temporary limit); otherwise the plain wording.
    Description: who can join, then the loan rule, both as the notice says them.
    """
    title_name = guide["title_name"]
    # 중구 exists in other cities too.
    shown_name = f"서울 {title_name}" if guide.get("area") == "중구" else title_name
    loan_limit = (guide.get("loan_limit") or "").strip()
    summary = loan_summary(loan_limit)
    brands = _guide_app_brands(guide)
    app_part = f", {'·'.join(brands)} 앱" if brands else ""
    if summary["count"] and summary["days"] and "임시" not in loan_limit:
        # Where 구독형 runs too (its own monthly limit), the numbers are 소장형's:
        # "대출 7권·15일, 교보문고·부커스 앱" would read as 부커스 7권·15일.
        label = "소장형" if _guide_offers_subscription(guide) else "대출"
        title = f"{shown_name} 이용방법 - {label} {summary['count']}·{summary['days']}{app_part} | Soulib"
    else:
        loan_label = "대출 권수" if loan_limit else "대출 안내"
        title = f"{shown_name} 이용방법 - 회원가입, {loan_label}, 전자책 앱 | Soulib"
    # "도서대출회원(정회원): 서울시 …" would read "이용 자격: …: …".
    eligibility = _first_sentence(guide.get("eligibility")).replace(": ", " - ", 1)
    loan = _first_sentence(loan_limit)
    parts = []
    if eligibility:
        parts.append(f"이용 자격: {eligibility}")
    if loan:
        parts.append(f"대출: {loan}")
    # Only what the page really shows.
    covered = [label for label, present in (("회원가입", guide.get("signup")), ("앱 이용 방법", guide.get("apps"))) if present]
    if covered:
        parts.append(f"{'과 '.join(covered)}을 함께 정리했습니다.")
    if eligibility or loan:
        description = " ".join(parts)
    else:
        # The notice gave neither rule: say only what the page shows.
        named = [p for p in guide["platforms"] if p not in _GUIDE_INTERNAL_PLATFORM_LABELS]
        runs_on = f" {'·'.join(named)} 전자책으로 운영됩니다." if named else ""
        description = f"{title_name}({guide['name']}) 이용 안내입니다.{runs_on} 공식 홈페이지로 바로 갈 수 있습니다."
    return title, description

# Hand-written search snippets for guides whose generic text was vague.
# Facts come from web/data/library_guides_research.json (checked 2026-12-03);
# smoke_test checks they still match that file.
# 은평·동대문·양천·교육청·강동·마포 (12-21): searched as "OO구 전자도서관", so the name comes
# first, then what the page does (book search box, rules).
_GUIDE_META_OVERRIDES = {
    "eunpyeong": (
        "은평구 전자도서관 책 검색·이용방법 - 대출 10권·7일, 리브로피아 앱 | Soulib",
        "은평구 전자도서관에 있는 책을 제목이나 저자로 찾을 수 있습니다."
        " 은평구 공공도서관 도서대출 회원이면 통합 1인 10권·7일까지 빌릴 수 있습니다."
        " 리브로피아 앱은 처음 쓰기 전에 PC에서 은평구립전자도서관에 로그인해야 인증됩니다.",
    ),
    "dongdaemun": (
        "동대문구 전자도서관 책 검색·이용방법 - 대출 5권·7일, 교보문고·YES24 앱 | Soulib",
        "동대문구 전자도서관에 있는 책을 제목이나 저자로 찾을 수 있습니다."
        " 동대문구립도서관 정회원만 빌릴 수 있습니다."
        " 대출: 1인 최대 5권, 7일(1회 7일 연장 가능), 기간 경과 시 자동 반납.",
    ),
    "yangcheon": (
        "양천구 전자도서관 책 검색·이용방법 - 소장형 3권·14일, 교보문고·북큐브 앱 | Soulib",
        "양천구 전자도서관에 있는 책을 제목이나 저자로 찾을 수 있습니다."
        " 양천구립도서관 회원카드가 있으면 이용합니다."
        " 대출: 소장형 1인 3권, 14일(1권당 1회 7일 연장, 예약자 있으면 불가). 구독형은 월 5권, 14일.",
    ),
    "gangdong": (
        "강동구 전자도서관 책 검색·이용방법 - 소장형 5권·15일, YES24·교보문고 앱 | Soulib",
        "강동구 전자도서관에 있는 책을 제목이나 저자로 찾을 수 있습니다."
        " 강동구립도서관 정회원이 이용합니다."
        " 대출: 소장형 전자책 최대 5권, 15일, 연장 불가. 구독형은 월 8권, 15일.",
    ),
    # The official notice gives no loan limit, so no numbers here.
    "mapo": (
        "마포구 전자도서관 책 검색·이용방법 - 회원증 발급, 교보문고 앱 | Soulib",
        "마포구 전자도서관에 있는 책을 제목이나 저자로 찾을 수 있습니다."
        " 마포구립도서관 회원증이 있는 정회원이 이용합니다."
        " 회원증은 도서관을 방문해 받고, 서울시민은 서울온 앱에서 모바일 회원증을 받을 수도 있습니다.",
    ),
    # Searched as "서울도서관 전자책", "서울도서관 전자책 이용 방법", "서울도서관 정회원" (12-17).
    # The 20권 covers 국내 전자책·오디오북; 구독형 has no loan limit, so the numbers are 소장형's.
    "seoul": (
        "서울도서관 전자책 이용방법 - 정회원 가입, 소장형 20권(오디오북 포함)·15일 | Soulib",
        "서울 시민이나 서울에서 일하거나 학교에 다니면 서울도서관 정회원으로 전자책을 빌릴 수 있습니다."
        " 온라인 회원증은 비대면 자격확인으로 발급합니다."
        " 국내 전자책·오디오북은 1인 20권, 15일, 1회 7일 연장. 구독형 전자책은 대출 수 제한 없이 이용합니다.",
    ),
    # "소장형" stays next to the numbers: 부커스 구독형 has its own (monthly) limit.
    "sen": (
        "서울시교육청 전자도서관 책 검색·이용방법 - 소장형 10권·7일, 정회원 가입 | Soulib",
        "서울시교육청 전자도서관에 있는 책을 제목이나 저자로 찾을 수 있습니다."
        " 서울에 살거나 서울에서 일하거나 학교에 다니면 통합도서관에 가입하고 자격 확인을 거쳐 정회원이 될 수 있습니다."
        " 소장형 전자책은 1인 10권, 7일, 1회 연장. 구독형은 부커스 앱에서 따로 빌립니다.",
    ),
}


@app.route("/libraries/<key>")
def library_guide_page(key):
    guide = get_library_guide(key)
    if not guide:
        abort(404)
    canonical_url = _public_url(f"/libraries/{key}")
    try:
        record = guide_availability.guide_record(guide)
    except Exception as exc:  # the record is extra; the page must still render
        print(f"[guide availability skipped] {type(exc).__name__}")
        record = None
    books, book_total = _guide_book_list(guide, record)
    guide_check = None
    if record and any(book["guide_state"] for book in books):
        # The headline counts the books on the page as the record found them; the
        # page's own later checks change the marks only, never these numbers.
        checked = [book for book in books if book["guide_state"]]
        guide_check = {"label": record["label"], "total": len(checked),
                       "available": sum(1 for book in checked if book["guide_state"] == "available")}
    try:
        guide_loan = loan_summary(guide.get("loan_limit"))
    except Exception:  # the summary card falls back to '공식 안내 확인'
        guide_loan = {"count": "", "days": "", "renew": "", "renew_times": ""}
    # One main button (the first, owned collection); other collections with their own address
    # become text links under it. 교육청's two collections share one address, so it has one.
    seen = set()
    extra_links = []
    for row in guide["collections"]:
        if row["homepage_url"] in seen:
            continue
        seen.add(row["homepage_url"])
        if row is not guide["collections"][0]:
            extra_links.append(row)
    meta_title, meta_description = _guide_meta(guide)
    override = _GUIDE_META_OVERRIDES.get(key)
    if override:
        meta_title, meta_description = override
    structured = {
        "@context": "https://schema.org",
        "@graph": [
            {
                "@type": "Library",
                "name": guide["name"],
                "url": guide["homepage_url"],
                "areaServed": f"서울특별시 {guide['area']}" if guide["key"] not in {"seoul", "sen"} else "서울특별시",
            },
            {
                "@type": "BreadcrumbList",
                "itemListElement": [
                    {"@type": "ListItem", "position": 1, "name": "Soulib", "item": _public_url("/")},
                    {"@type": "ListItem", "position": 2, "name": "구별 전자도서관", "item": _public_url("/libraries")},
                    {"@type": "ListItem", "position": 3, "name": guide["title_name"], "item": canonical_url},
                ],
            },
        ],
    }
    return render_template(
        "library_guides.html",
        guides=get_library_guides(),
        guide=guide,
        guide_books=books,
        guide_book_total=book_total,
        guide_check=guide_check,
        guide_loan=guide_loan,
        guide_extra_links=extra_links,
        grid_guides=home_guides(),
        show_topbar=False,
        topbar_desc="",
        active_tab="home",
        canonical_url=canonical_url,
        meta_title=meta_title,
        meta_description=meta_description,
        og_title=meta_title,
        og_description=meta_description,
        og_url=canonical_url,
        structured_data=structured,
    )


@app.errorhandler(404)
def page_not_found(error):
    """Korean not-found page for people; APIs and data files keep a plain 404."""
    try:
        path = request.path or ""
        if path.startswith("/api/") or path.endswith((".xml", ".txt", ".json", ".js", ".css", ".png", ".jpg", ".svg", ".ico")):
            return error
        return render_template(
            "not_found.html",
            show_topbar=False,
            topbar_desc="",
            active_tab="home",
            robots_meta="noindex,follow",
        ), 404
    except Exception:
        return error


INDEXNOW_KEY = "951c35924634837c86224f55347d2d9d"


@app.route(f"/{INDEXNOW_KEY}.txt")
def indexnow_key_file():
    return Response(INDEXNOW_KEY, mimetype="text/plain")


def _rfc822(date_text):
    try:
        parsed = time.strptime(date_text[:10], "%Y-%m-%d")
    except Exception:
        parsed = time.gmtime()
    return time.strftime("%a, %d %b %Y 09:00:00 +0900", parsed)


@app.route("/blog/rss.xml")
@app.route("/rss.xml")
def blog_rss():
    from xml.sax.saxutils import escape

    base = _sitemap_base_url()
    posts = get_blog_posts()[:30]
    parts = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom">',
        "<channel>",
        "<title>Soulib 블로그</title>",
        f"<link>{base}/blog</link>",
        "<description>서울 공공 전자도서관에서 빌려 읽을 수 있는 책 이야기</description>",
        "<language>ko</language>",
        f'<atom:link href="{base}/blog/rss.xml" rel="self" type="application/rss+xml"/>',
    ]
    if posts:
        parts.append(f"<lastBuildDate>{_rfc822(posts[0].get('date') or '')}</lastBuildDate>")
    for post in posts:
        url = f"{base}/blog/{post['slug']}"
        parts.append("<item>")
        parts.append(f"<title>{escape(post.get('title') or '')}</title>")
        parts.append(f"<link>{url}</link>")
        parts.append(f'<guid isPermaLink="true">{url}</guid>')
        parts.append(f"<pubDate>{_rfc822(post.get('date') or '')}</pubDate>")
        if post.get("description"):
            parts.append(f"<description>{escape(post['description'])}</description>")
        parts.append("</item>")
    parts.append("</channel></rss>")
    return Response("\n".join(parts), mimetype="application/rss+xml")


@app.route('/my-shelf')
def my_shelf_page():
    return render_template(
        "my_shelf.html",
        show_topbar=False,
        topbar_desc="",
        active_tab="shelf",
        shelf_share_enabled=_shared_shelves_available(),
    )


@app.route("/api/shelves/share", methods=["POST"])
def api_share_shelf():
    payload = request.get_json(silent=True) or {}
    list_meta = payload.get("list") if isinstance(payload.get("list"), dict) else {}
    books_raw = payload.get("books") if isinstance(payload.get("books"), list) else []
    books = []
    seen = set()
    for raw in books_raw[:MAX_SHARED_SHELF_BOOKS]:
        book = _normalize_shared_book(raw)
        if not book:
            continue
        dedupe_key = book.get("key") or f"{book['title']}|{book.get('author')}|{book.get('publisher')}"
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        books.append(book)
    if not books:
        return jsonify({"error": "공유할 책이 없어요."}), 400

    title = _clean_shared_text(list_meta.get("name") or payload.get("title"), 80) or "공유 서재"
    description = _clean_shared_text(list_meta.get("description") or payload.get("description"), 300)
    try:
        shelf = _create_shared_shelf(title, description, books)
    except Exception as e:
        print(f"[shelf error] shared shelf create failed: {e}")
        print(traceback.format_exc())
        return jsonify({"error": "공유 서재 저장소에 연결하지 못했어요."}), 503
    return jsonify({"slug": shelf["slug"], "url": _shared_shelf_public_url(shelf["slug"]), "shelf": shelf}), 201


@app.route("/shelf/<slug>")
def shared_shelf_page(slug):
    slug = _clean_shared_text(slug, 40)
    try:
        shelf = _get_shared_shelf(slug, increment_view=True)
    except Exception as e:
        print(f"[shelf error] shared shelf read failed: {e}")
        print(traceback.format_exc())
        return render_template(
            "shared_shelf.html",
            shelf=None,
            # No storage yet (the share button is off): an old link says so plainly.
            error=("지금은 공유 서재를 열 수 없어요." if not _shared_shelves_available()
                   else "공유 서재를 불러오지 못했어요. 잠시 후 다시 열어 주세요."),
            show_topbar=False,
            topbar_desc="",
            active_tab="shelf",
        ), 503
    if not shelf:
        return render_template(
            "shared_shelf.html",
            shelf=None,
            error="공유 서재를 찾지 못했어요.",
            show_topbar=False,
            topbar_desc="",
            active_tab="shelf",
        ), 404
    return render_template(
        "shared_shelf.html",
        shelf=shelf,
        error=None,
        show_topbar=False,
        topbar_desc="",
        active_tab="shelf",
    )


@app.route('/robots.txt')
def robots_txt():
    return send_from_directory(STATIC_ROOT, "robots.txt")


@app.route("/favicon.ico")
def favicon_ico():
    return send_from_directory(os.path.join(STATIC_ROOT, "img"), "favicon.ico")


@app.route("/sitemap.xml")
def sitemap_index():
    base = _sitemap_base_url()
    _, pages = _sitemap_stats()
    today = time.strftime("%Y-%m-%d")
    parts = ['<?xml version="1.0" encoding="UTF-8"?>']
    parts.append('<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">')
    parts.append(f"<sitemap><loc>{base}/sitemap-static.xml</loc><lastmod>{today}</lastmod></sitemap>")
    parts.append(f"<sitemap><loc>{base}/sitemap-ebooks.xml</loc><lastmod>{today}</lastmod></sitemap>")
    for page in range(1, pages + 1):
        parts.append(
            f"<sitemap><loc>{base}/sitemap-books-{page}.xml</loc><lastmod>{today}</lastmod></sitemap>"
        )
    parts.append("</sitemapindex>")
    xml = "\n".join(parts)
    return Response(xml, mimetype="application/xml")


# Static sitemap lastmod is the day the page's content last changed, not today: when every
# URL claims a change every day, Google stops trusting lastmod and is slower to pick up new
# and changed pages (seo-win-plan 12-17). The home page and guides change with the morning
# loan record; the rest follow their own data. Bump HOME_CONTENT_UPDATED and a landing page's
# "updated" when their text changes.
HOME_CONTENT_UPDATED = "2026-12-17"
SEO_LANDING_UPDATED = {
    "ebook-search": "2026-12-12",
    "digital-library-search": "2026-12-12",
    "seoul-ebook-library-search": "2026-12-17",
}


def _day(value) -> str:
    """YYYY-MM-DD from a date, datetime or ISO string; "" when there is none."""
    if isinstance(value, (date, datetime)):
        return value.strftime("%Y-%m-%d")
    text = str(value or "").strip()
    return text[:10] if re.match(r"\d{4}-\d{2}-\d{2}", text) else ""


def _guide_lastmod(guide) -> str:
    record = guide_availability.guide_record(guide)
    if record:
        return _day(record["checked_at"])
    return max(_day(guide.get("checked_at")), _day(guide.get("subscription_checked_at")))


def _static_sitemap_entries():
    """[(path, lastmod)] for the static sitemap; lastmod may be "" (left out)."""
    guides = get_library_guides()
    guide_days = {guide["key"]: _guide_lastmod(guide) for guide in guides}
    newest_guide = max(guide_days.values(), default="")
    posts = get_blog_posts()
    newest_post = max((_day(post.get("date")) for post in posts), default="")
    entries = [
        ("/", max(HOME_CONTENT_UPDATED, newest_guide)),
        ("/blog", newest_post),
        ("/books", _day(catalog_generated_at())),
        ("/libraries", newest_guide),
    ]
    entries.extend(
        (page["path"], SEO_LANDING_UPDATED.get(slug, "")) for slug, page in SEO_LANDING_PAGES.items()
    )
    entries.extend((f"/libraries/{guide['key']}", guide_days[guide["key"]]) for guide in guides)
    entries.extend(
        (f"/blog/category/{topic['slug']}", _day((topic.get("latest") or {}).get("date")))
        for topic in get_blog_categories(posts)
        if topic["count"]
    )
    entries.extend((f"/blog/{post['slug']}", _day(post.get("date"))) for post in posts)
    return entries


@app.route("/sitemap-static.xml")
def sitemap_static():
    base = _sitemap_base_url()
    parts = ['<?xml version="1.0" encoding="UTF-8"?>']
    parts.append('<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">')
    for path, lastmod in _static_sitemap_entries():
        loc = f"<loc>{base}{path}</loc>"
        parts.append(f"<url>{loc}<lastmod>{lastmod}</lastmod></url>" if lastmod else f"<url>{loc}</url>")
    parts.append("</urlset>")
    xml = "\n".join(parts)
    return Response(xml, mimetype="application/xml")


@app.route("/sitemap-ebooks.xml")
def sitemap_ebooks():
    base = _sitemap_base_url()
    today = time.strftime("%Y-%m-%d")
    parts = ['<?xml version="1.0" encoding="UTF-8"?>']
    parts.append('<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">')
    records = book_page_changes.load()
    for book in get_seo_books():
        # The day the page's content last changed (web/book_page_changes.py), or its write-up's
        # "updated" day if later. A book not recorded yet keeps its holdings check day.
        checked = _day((book.get("snapshot") or {}).get("checked_at")) or today
        lastmod = book_page_changes.changed_day(book, checked, records)
        story = get_book_story(book["slug"])
        lastmod = max(lastmod, _day((story or {}).get("updated")))
        parts.append(f"<url><loc>{base}/books/{quote(book['slug'])}</loc><lastmod>{lastmod}</lastmod></url>")
    parts.append("</urlset>")
    return Response("\n".join(parts), mimetype="application/xml")


@app.route("/sitemap-books-<int:page>.xml")
def sitemap_books(page: int):
    _, pages = _sitemap_stats()
    if page < 1 or page > pages:
        return Response("not found", status=404, mimetype="text/plain")
    base = _sitemap_base_url()
    today = time.strftime("%Y-%m-%d")
    ids = _sitemap_page_ids(page)
    parts = ['<?xml version="1.0" encoding="UTF-8"?>']
    parts.append('<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">')
    for book_id in ids:
        parts.append(
            f"<url><loc>{base}/book/{book_id}</loc>"
            f"<lastmod>{today}</lastmod><changefreq>weekly</changefreq></url>"
        )
    parts.append("</urlset>")
    xml = "\n".join(parts)
    return Response(xml, mimetype="application/xml")


@app.route('/naver502d24e941f50b3d3341745ef4de5f43.html')
def naver_verify():
    return send_from_directory(STATIC_ROOT, "naver502d24e941f50b3d3341745ef4de5f43.html")


@app.route('/naver520d24e941f50b3d3341745ef4de5f43.html')
def naver_verify_alt():
    return send_from_directory(STATIC_ROOT, "naver520d24e941f50b3d3341745ef4de5f43.html")


@app.route('/book/<int:book_id>')
def book_detail(book_id: int):
    if not legacy_db_available():
        return redirect(url_for("search_page"), code=301)
    try:
        detail = get_book_meta(book_id)
    except Exception as e:
        print(f"[db warning] legacy book detail unavailable for {book_id}: {e}")
        detail = None
    if not detail:
        return render_template(
            "book.html",
            book=None,
            error="이전 상세 페이지는 지금 지원하지 않아요. 검색에서 다시 찾아 주세요.",
            show_topbar=False,
            topbar_desc="",
            active_tab="search",
        ), 404
    return render_template(
        "book.html",
        book=detail,
        error=None,
        show_topbar=False,
        topbar_desc="",
        active_tab="search",
    )


@app.route("/api/book_libraries")
def api_book_libraries():
    raw_id = (request.args.get("book_id") or "").strip()
    try:
        book_id = int(raw_id)
    except Exception:
        return jsonify({"error": "invalid_book_id"}), 400

    if not legacy_db_available():
        return jsonify({"error": "legacy_detail_unavailable", "libraries": [], "counts": {}}), 404

    cached = LIB_DETAIL_CACHE.get(book_id)
    now = time.time()
    if cached and now - cached["ts"] < LIB_DETAIL_TTL_SEC:
        return jsonify(cached["payload"])

    try:
        detail = get_book_detail(book_id)
    except Exception as e:
        print(f"[db warning] legacy book libraries unavailable for {book_id}: {e}")
        return jsonify({"error": "legacy_detail_unavailable", "libraries": [], "counts": {}}), 404
    if not detail:
        return jsonify({"error": "not_found"}), 404
    payload = {
        "book_id": detail["id"],
        "counts": detail.get("counts") or {},
        "libraries": detail.get("libraries") or [],
    }
    LIB_DETAIL_CACHE[book_id] = {"ts": now, "payload": payload}
    return jsonify(payload)


@app.route('/api/search')
def search():
    query = request.args.get('query', '').strip()
    if not query:
        return jsonify({"total": 0, "items": []})

    try:
        limit = int(request.args.get('limit', '20'))
    except ValueError:
        limit = 20
    try:
        offset = int(request.args.get('offset', '0'))
    except ValueError:
        offset = 0

    try:
        return jsonify(
            run_live_search(
                query=query,
                field=(request.args.get("field") or "title_author").strip(),
                providers_raw=(request.args.get("providers") or "").strip(),
                libraries_raw=(request.args.get("libraries") or "").strip(),
                limit=limit,
                offset=offset,
                refine=(request.args.get("refine") or "").strip(),
            )
        )
    except Exception as exc:
        print(f"[live search compatibility error] {exc}")
        print(traceback.format_exc())
        return jsonify({"error": "실시간 검색 처리 오류 발생", "total": 0, "items": []}), 502


@app.route("/api/books")
def api_books():
    raw_ids = (request.args.get("ids") or "").strip()
    if not raw_ids:
        return jsonify([])

    if not legacy_db_available():
        return jsonify([])

    ids = []
    for part in raw_ids.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            ids.append(int(part))
        except ValueError:
            continue

    if not ids:
        return jsonify([])

    try:
        conn = get_db_conn()
    except Exception as e:
        print(f"[books db warning] {e}")
        return jsonify([])
    try:
        placeholders = ",".join("?" for _ in ids)
        cur = conn.execute(
            f"""
            SELECT id, title, author, publisher, image_url, merge_group_id, canonical_id, publisher_norm
            FROM books
            WHERE id IN ({placeholders})
            """,
            ids,
        )
        rows = cur.fetchall()
        by_id = {}
        for row in rows:
            row_id = row.get("id")
            if row_id is not None:
                by_id[int(row_id)] = row

        results = []
        seen_groups = set()
        for requested_id in ids:
            r = by_id.get(requested_id)
            if not r:
                continue
            group_id = r.get("merge_group_id") or r.get("canonical_id") or r.get("id")
            publisher_norm = r.get("publisher_norm") or ""
            group_key = f"{group_id}:{publisher_norm}"
            if group_key in seen_groups:
                continue
            seen_groups.add(group_key)
            results.append(
                {
                    "book_id": r["id"],
                    "title": clean_display_title(r["title"] or ""),
                    "author": r["author"] or "",
                    "publisher": r["publisher"] or "",
                    "image_url": r["image_url"] or "",
                }
            )
        return jsonify(results)
    finally:
        conn.close()


if __name__ == '__main__':
    port = int(os.environ.get("LIBRARY_SEARCH_PORT") or os.environ.get("PORT", "5001"))
    app.run(host='0.0.0.0', port=port)
