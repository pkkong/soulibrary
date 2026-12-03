"""Guide pages for each Seoul public e-library (/libraries/<key>).

Structure (which collections, which supplier, homepage) comes from config.LIBRARIES.
Joining rules, loan limits and reader apps come from a researched snapshot of each
library's official notice (web/data/library_guides_research.json). Fields that
were not confirmed from an official source stay empty and are not shown.
"""

import json
import os
import re
import threading

from config import LIBRARIES

DATA_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "library_guides_research.json")

# key, display name (district), search-friendly region label
GUIDE_ORDER = [
    ("jongno", "종로구"), ("junggu", "중구"), ("yongsan", "용산구"), ("seongdong", "성동구"),
    ("gwangjin", "광진구"), ("dongdaemun", "동대문구"), ("jungnang", "중랑구"), ("seongbuk", "성북구"),
    ("gangbuk", "강북구"), ("dobong", "도봉구"), ("nowon", "노원구"), ("eunpyeong", "은평구"),
    ("seodaemun", "서대문구"), ("mapo", "마포구"), ("yangcheon", "양천구"), ("gangseo", "강서구"),
    ("guro", "구로구"), ("geumcheon", "금천구"), ("yeongdeungpo", "영등포구"), ("dongjak", "동작구"),
    ("gwanak", "관악구"), ("seocho", "서초구"), ("gangnam", "강남구"), ("songpa", "송파구"),
    ("gangdong", "강동구"), ("seoul", "서울도서관"), ("sen", "서울시교육청"),
]

PLATFORM_NAMES = {
    "Kyobo_New": "교보문고",
    "Kyobo": "교보문고",
    "YES24": "YES24",
    "Bookcube": "북큐브",
    "Bookers": "북커스",
    "Mixed": "여러 공급사",
    "Unknown": "자체 플랫폼",
}

_LOCK = threading.Lock()
_CACHE = {"mtime": None, "research": {}, "checked_at": ""}


def guide_key_for_code(code):
    code = (code or "").strip()
    if code in {"sen_owned", "sen_subs"}:
        return "sen"
    for suffix in ("_owned", "_subs"):
        if code.endswith(suffix):
            return code[: -len(suffix)]
    return code


def _research():
    try:
        mtime = os.path.getmtime(DATA_PATH)
    except OSError:
        return {}, ""
    with _LOCK:
        if _CACHE["mtime"] != mtime:
            try:
                with open(DATA_PATH, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except Exception:
                data = {}
            rows = {}
            for row in data.get("libraries") or []:
                if isinstance(row, dict) and row.get("key"):
                    rows[row["key"]] = row
            _CACHE.update({"mtime": mtime, "research": rows, "checked_at": data.get("checked_at") or ""})
        return _CACHE["research"], _CACHE["checked_at"]


def _collections(key):
    collections = []
    for code, lib in LIBRARIES.items():
        if guide_key_for_code(code) != key:
            continue
        subscription = lib.get("service_type") == "Subscription"
        collections.append(
            {
                "code": code,
                "name": lib.get("library_name") or lib.get("name") or code,
                "kind": "구독형" if subscription else "소장형",
                "subscription": subscription,
                "platform": PLATFORM_NAMES.get(lib.get("platform") or "", lib.get("platform") or ""),
                "homepage_url": lib.get("homepage_url") or "",
            }
        )
    collections.sort(key=lambda row: row["subscription"])
    return collections


def _public_text(value):
    """Drop research notes like "(세부 조건 미확인)" from text shown to readers."""
    if not isinstance(value, str):
        return ""
    value = re.sub(r"\s*\([^()]*미확인[^()]*\)", "", value)
    return value.strip()


def _clean_list(value):
    if isinstance(value, str):
        value = [value]
    return [str(item).strip() for item in value or [] if str(item).strip()]


def get_library_guides():
    research, checked_at = _research()
    guides = []
    for key, area in GUIDE_ORDER:
        collections = _collections(key)
        if not collections:
            continue
        row = research.get(key) or {}
        name = (row.get("name") or "").strip() or collections[0]["name"]
        title_name = f"{area} 전자도서관"
        named = [p for p in sorted({row["platform"] for row in collections}) if p not in {"자체 플랫폼", "여러 공급사", ""}]
        platform_phrase = f"{'·'.join(named)} 전자책을" if named else "전자책을"
        if any(row["platform"] == "여러 공급사" for row in collections):
            platform_phrase = "여러 공급사의 전자책을"
        guides.append(
            {
                "key": key,
                "area": area,
                "name": name,
                "title_name": title_name,
                "platform_phrase": platform_phrase,
                "collections": collections,
                "codes": [row["code"] for row in collections],
                "homepage_url": collections[0]["homepage_url"],
                "platforms": sorted({row["platform"] for row in collections if row["platform"]}),
                "has_subscription": any(row["subscription"] for row in collections),
                "eligibility": _public_text(row.get("eligibility")),
                "signup": _public_text(row.get("signup")),
                "loan_limit": _public_text(row.get("loan_limit")),
                "apps": _clean_list(row.get("apps")),
                "subscription_note": _public_text(row.get("subscription")),
                "sources": _clean_list(row.get("sources"))[:3],
                "checked": bool(row.get("checked")),
                "checked_at": checked_at,
            }
        )
    return guides


def get_library_guide(key):
    for guide in get_library_guides():
        if guide["key"] == key:
            return guide
    return None
