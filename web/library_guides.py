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
from live_search.connectors.bookers import _login_url as bookers_login_url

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


# Collections whose code does not end in _owned/_subs.
EXTRA_COLLECTION_GUIDES = {"songpa_bookmuseum": "songpa", "seodaemun_sam": "seodaemun"}


def guide_key_for_code(code):
    code = (code or "").strip()
    if code in {"sen_owned", "sen_subs"}:
        return "sen"
    if code in EXTRA_COLLECTION_GUIDES:
        return EXTRA_COLLECTION_GUIDES[code]
    for suffix in ("_owned", "_subs"):
        if code.endswith(suffix):
            return code[: -len(suffix)]
    return code


SCREEN_PATH = os.path.join(os.path.dirname(DATA_PATH), "library_guides_screen.json")
_SCREEN_CACHE = {"mtime": None, "rows": {}}
_SCREEN_FIELDS = ("eligibility", "signup", "loan_limit", "subscription_note")


# One name per reader app, as the app stores list it (App Store, 12-18); other names stay as researched.
_APP_STORE_NAMES = (
    (("yes24", "예스24"), "예스24 전자도서관"),
    (("교보",), "교보문고 전자도서관"),
    (("웅진",), "웅진북센 EBOOK"),
)


def screen_apps(apps):
    names = []
    for app in apps or []:
        low = app.lower()
        name = next((store for needles, store in _APP_STORE_NAMES if any(n in low for n in needles)), app)
        if name not in names:
            names.append(name)
    return names


def _screen_text():
    """'-어요' wording for the guide pages (screen only); titles and descriptions keep the research text."""
    try:
        mtime = os.path.getmtime(SCREEN_PATH)
    except OSError:
        return {}
    with _LOCK:
        if _SCREEN_CACHE["mtime"] != mtime:
            try:
                with open(SCREEN_PATH, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except Exception:
                data = {}
            _SCREEN_CACHE.update({"mtime": mtime, "rows": {k: v for k, v in data.items() if isinstance(v, dict)}})  # includes _source_labels
        return _SCREEN_CACHE["rows"]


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
                # Bookers' plain login page leaves the library blank; fill in its name and code.
                "homepage_url": bookers_login_url(lib) if lib.get("platform") == "Bookers" else lib.get("homepage_url") or "",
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
        guides.append(
            {
                "key": key,
                "area": area,
                "name": name,
                "title_name": title_name,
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
                # A later check of the subscription line only; the rest stays at checked_at.
                "subscription_checked_at": (row.get("subscription_checked_at") or "").strip(),
            }
        )
        guides[-1]["screen_apps"] = screen_apps(guides[-1]["apps"])
        # Bottom links carry what each page is; unknown ones stay '공식 안내' (numbered if several).
        labels = _screen_text().get("_source_labels") or {}
        named = [(url, labels.get(url) or "") for url in guides[-1]["sources"]]
        blanks = sum(1 for _, label in named if not label)
        n = 0
        source_links = []
        for url, label in named:
            if not label:
                n += 1
                label = f"공식 안내 {n}" if blanks > 1 else "공식 안내"
            source_links.append({"url": url, "label": label})
        guides[-1]["source_links"] = source_links
        # What the page shows: the '-어요' wording where there is one, else the research text.
        screen_row = _screen_text().get(key) or {}
        guides[-1]["screen"] = {
            field: (_public_text(screen_row.get(field)) if guides[-1][field] and screen_row.get(field) else guides[-1][field])
            for field in _SCREEN_FIELDS
        }
        # Summary card '이용 대상' is a noun list (no period); the full sentence goes below
        # only when it says more than that list.
        who = (screen_row.get("who") or "").strip() if guides[-1]["eligibility"] else ""
        who_text = guides[-1]["screen"]["eligibility"] or ""
        residue = who_text.replace(who, "", 1).strip() if who else who_text
        guides[-1]["screen"]["who"] = who
        guides[-1]["screen"]["who_split"] = [part for part in re.split(r"(\([^)]*\))", who) if part]
        guides[-1]["screen"]["who_more"] = screen_row["who_more"] if isinstance(screen_row.get("who_more"), bool) else bool(who_text) and not re.fullmatch(r"(이면|면|이|가|만)?\s*이용할 수 있어요\.", residue)
    return guides


_APP_GROUPS = [
    ("YES24", ("yes24", "예스24")),
    ("교보문고", ("교보",)),
    ("북큐브", ("북큐브",)),
    ("웅진북센", ("웅진",)),
    ("부커스·북커스", ("부커스", "북커스")),
    ("알라딘", ("알라딘",)),
    ("리브로피아", ("리브로피아",)),
    ("오디언", ("오디언",)),
]


def loan_summary(text):
    """Short loan facts for the comparison table, read from the official-notice text.

    Returns {"count": "10권", "days": "15일", "renew": "불가"|"가능"|""}; empty strings
    when the notice did not say. The full text stays on each guide page.
    """
    # E-book rules only: audiobook sentences carry their own limits.
    sentences = [part for part in re.split(r"(?<=[.])\s+", text or "") if not part.strip().startswith("오디오북")]
    text = " ".join(sentences)
    count = re.search(r"(\d+)\s*권", text)
    days = re.search(r"(?<!월 )(?<!월)(\d+)\s*일", text)
    renew = ""
    if re.search(r"연장\s*(불가|없음)", text):
        renew = "불가"
    elif "연장" in text:
        renew = "가능"
    # How many times, when the notice says it near '연장' ("연장 권당 1회", "1회 7일 연장").
    times = ""
    if renew == "가능":
        for match in re.finditer(r"연장", text):
            near = re.search(r"(\d+)\s*회", text[max(0, match.start() - 14):match.end() + 14])
            if near:
                times = f"{near.group(1)}회"
                break
        if not times and re.search(r"한 번 연장", text):
            times = "1회"
    return {
        "count": f"{count.group(1)}권" if count else "",
        "days": f"{days.group(1)}일" if days else "",
        "renew": renew,
        "renew_times": times,
    }


def guides_by_app(guides):
    """Which districts use which reader app (from each guide's researched app list).

    Only apps confirmed in the official notice count; the supplier in config is not
    a reader app, so a guide without researched apps is left out.
    """
    groups = []
    for label, needles in _APP_GROUPS:
        members = []
        for guide in guides:
            names = " ".join(guide.get("apps") or []).lower()
            if names and any(needle in names for needle in needles):
                members.append(guide)
        if members:
            groups.append({"label": label, "guides": members})
    return groups


def get_library_guide(key):
    for guide in get_library_guides():
        if guide["key"] == key:
            return guide
    return None
