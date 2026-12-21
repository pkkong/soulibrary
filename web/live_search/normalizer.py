import re
from html import unescape
from urllib.parse import urlencode

from live_search.covers import best_cover_url, compact_cover_candidates, cover_candidates_for_item


def normalize_text(value: str) -> str:
    text = str(value or "").lower()
    text = re.sub(r"[\u200b\ufeff]", "", text)
    text = re.sub(r"[\s\[\]\(\){}<>.,/|\\\-_:;\"'`~!?]", "", text)
    return text


_BRACKET_RE = re.compile(r"(\([^)]*\)|\[[^\]]*\])")
_VOLUME_MARKER_RE = re.compile(r"^(상|중|하|전|후|[0-9]+|[0-9]+권|[ivxlcdm]+)$", re.IGNORECASE)
_HANGUL_RE = re.compile(r"[가-힣]")


def _strip_descriptive_bracket(match: re.Match) -> str:
    value = match.group(0)
    inner = value[1:-1].strip()
    compact = normalize_text(inner)
    if not compact or _VOLUME_MARKER_RE.match(compact):
        return value
    if re.search(r"[A-Za-z]", inner) or len(compact) >= 4:
        return " "
    return value


def _compact_hyphen_subtitle_left(text: str) -> str:
    if text.count("-") != 1:
        return ""
    left, right = [part.strip() for part in text.split("-", 1)]
    if not left or not right:
        return ""
    if len(normalize_text(left)) < 3:
        return ""
    if not (_HANGUL_RE.search(left) and _HANGUL_RE.search(right)):
        return ""
    return left


def normalize_title_for_group(value: str) -> str:
    text = str(value or "")
    text = _BRACKET_RE.sub(_strip_descriptive_bracket, text)
    left, separator, right = text.partition(":")
    if not separator:
        left, separator, right = text.partition("：")
    if not separator:
        left, separator, right = text.partition(" - ")
    if not separator:
        left = _compact_hyphen_subtitle_left(text)
        separator = "-" if left else ""
        right = text.split("-", 1)[1] if left else ""
    # "명견만리: 윤리, 기술, 중국, 교육 편" names a volume, not a subtitle: keep it,
    # so each 편 is its own book and "…: X 편" matches "… X 편".
    if separator and normalize_text(right).endswith("편"):
        separator = ""
    title = left if separator and len(normalize_text(left)) >= 3 else text
    return normalize_text(title) or normalize_text(value)


# A volume at the end of a title: '토지. 15', '골든아워 1', '개미2', '악령 (상)', '삼국지 제3권'.
# Not a volume: a year (1984, 트렌드 코리아 2018) or a version (거의 모든 것의 역사 2.0).
_VOLUME_END_RE = re.compile(
    r"^(?P<stem>.*?)(?:[\s.,\-]*(?:제\s*)?(?<!\d)(?<!\d\.)(?P<number>\d{1,2})\s*권?|[\s.,]+(?P<part>[상중하])(?:\s*권)?)$")
_VOLUME_BRACKET_RE = re.compile(r"[(\[]\s*(?:제\s*)?(\d{1,2}|[상중하])\s*권?(?:\s*,?\s*완결)?\s*[)\]]")
_VOLUME_ONLY_RE = re.compile(r"(?:제\s*)?(\d{1,2}|[상중하])\s*권?")


def _title_volume(value: str) -> tuple[str, str, str]:
    """(whole main title, title without its volume, volume or '')."""
    text = _VOLUME_BRACKET_RE.sub(r" \1 ", str(value or ""))
    text = _BRACKET_RE.sub(" ", text)
    main, separator, rest = re.sub(r"[：|ㅣ]|\s-\s", ":", text).partition(":")
    if separator and _VOLUME_ONLY_RE.fullmatch(rest.strip()):
        main = f"{main} {rest}"
    main = main.strip(" .,-")
    match = _VOLUME_END_RE.match(main)
    if not match or not normalize_text(match.group("stem")):
        return normalize_text(main), normalize_text(main), ""
    number = match.group("number")
    return normalize_text(main), normalize_text(match.group("stem")), str(int(number)) if number else match.group("part")


def title_volume(title: str, other: str) -> str:
    """The volume `other` adds to `title` ('토지', '토지. 15(4부 3권)' -> '15'), or ''."""
    whole = _title_volume(title)[0]
    _other_whole, stem, volume = _title_volume(other)
    return volume if whole and whole == stem else ""


def volumes_differ(left: str, right: str) -> bool:
    """True when only one title names a volume ('토지' / '동화 토지 1부 1' too), or one work's
    numbers differ. Such books are never taken for each other, whatever the cover."""
    left_whole, left_stem, left_volume = _title_volume(left)
    right_whole, right_stem, right_volume = _title_volume(right)
    if not left_whole or not right_whole or left_whole == right_whole:
        return False
    if bool(left_volume) != bool(right_volume) or title_volume(left, right) or title_volume(right, left):
        return True
    return left_stem == right_stem and left_volume != right_volume


_AUTHOR_ROLES = r"(?:지은이|글쓴이|옮긴이|지음|옮김|저자|역자|공저|공역|저|글|역)"
_COMMON_SURNAMES = "김이박최정강조윤장임한오서신권황안송류유전홍고문양손배백허남심노하곽성차주우구민진나엄채원천방"
_GLUED_TRANSLATOR_RE = re.compile(rf"(?:저|지음|글|엮음)[{_COMMON_SURNAMES}][가-힣]{{2}}")
_INITIAL_RE = re.compile(r"[A-Za-z]\.?")
_TRANSLATOR_PART_RE = re.compile(r"(?:^|[\s>\]])(?:옮김|옮긴이|역자|번역|역)\s*$")


def _primary_author(value: str) -> str:
    text = unescape(str(value or ""))
    # Some catalogs wrap names in literal <...>; remove known HTML tags first
    # so both <한강> 저 and <span>한강</span> 저 retain the author's name.
    text = re.sub(r"</?(?:a|b|br|em|i|span|strong)(?:\s[^<>]*)?/?>", " ", text, flags=re.I)
    text = re.split(r"[/,;|·]", text, maxsplit=1)[0]
    text = re.sub(r"\([^)]*\)", "", text)
    text = re.sub(r"\[[^\]]*\]", "", text)
    # An explicit wrapper is also a metadata boundary: <한강>저 is unambiguous.
    text = re.sub(rf">\s*{_AUTHOR_ROLES}\s*$", ">", text)
    text = text.replace("<", "").replace(">", "")
    text = " ".join(text.split())
    text = re.sub(rf"^{_AUTHOR_ROLES}(?:\s*[:：]\s*|\s+)", "", text)
    text = re.sub(rf"\s+{_AUTHOR_ROLES}$", "", text)
    tokens = text.split()
    # "팀 마샬 저김미선": the role glued to the translator's name. Only a last
    # word of role + common surname + two letters, so 말콤 글래드웰 and
    # 저스틴 게이츠 stay whole.
    if len(tokens) >= 2 and _GLUED_TRANSLATOR_RE.fullmatch(tokens[-1]):
        tokens = tokens[:-1]
    # "패트릭 J. 맥기니스" is "패트릭 맥기니스": drop a lone middle initial.
    if len(tokens) >= 3 and not _INITIAL_RE.fullmatch(tokens[0]):
        tokens = [tokens[0]] + [t for t in tokens[1:-1] if not _INITIAL_RE.fullmatch(t)] + [tokens[-1]]
    return " ".join(tokens).strip()


# "기시미 이치로 외 1명", "최인호 외", "알랭 드 보통 등저": the first author is the same book.
# Needs two letters before it, so 이외수 and 이등 stay whole.
_AUTHOR_TAIL_RE = re.compile(r"^(.{2,}?)(?:외[0-9]*명?|등저?)$")
# "KBS 명견만리 제작팀" / "KBS 제작진": the same broadcaster's team.
_TEAM_TAIL_RE = re.compile(r"^(.{2,}?)제작(?:팀|진)$")


_EDITOR_ROLE_RE = re.compile(r"(?<=\S\S)\s*(?:엮음|편역|편저)$")


def _comparable_author(value) -> str:
    """The author for comparing only, never for the screen: "수선재 엮음" / "수선재엮음" are 수선재.
    "원작" stays: it often marks an adaptation by someone else ('김재홍 글, 스콧 피츠제럴드 원작')."""
    return _EDITOR_ROLE_RE.sub("", _primary_author(value))


def normalize_author(value: str) -> str:
    normalized = normalize_text(_comparable_author(value)).replace("〈", "").replace("〉", "")
    normalized = _AUTHOR_TAIL_RE.sub(r"\1", normalized)
    normalized = _TEAM_TAIL_RE.sub(r"\1", normalized)
    author_aliases = {
        "andyweir": "앤디위어",
        "freidamcfadden": "프리다맥파든",
        "프라다맥파든": "프리다맥파든",
        "프리다맥파든김은영": "프리다맥파든",
        "프리다맥파든정미정": "프리다맥파든",
        "프리다맥파든황성연": "프리다맥파든",
    }
    return author_aliases.get(normalized, normalized)


def clean_author_display(value: str) -> str:
    text = _primary_author(value)
    if normalize_author(text) == "프리다맥파든":
        return "프리다 맥파든"
    return text


def _author_display_quality(value: str) -> int:
    text = str(value or "")
    score = 0
    if text:
        score += 10
    if "/" in text or "<" in text or ">" in text:
        score -= 4
    if any(token in text for token in ("지은이", "옮긴이", "저/", " 역", " 지음", " 옮김")):
        score -= 2
    if re.search(r"[A-Za-z]", text) and not re.search(r"[가-힣]", text):
        score -= 1
    return score


def author_names(value: str) -> set:
    """Every author named before the translator part: '장하준, 최재천, …' -> {장하준, 최재천, …}."""
    text = unescape(str(value or ""))
    text = re.sub(r"</?(?:a|b|br|em|i|span|strong)(?:\s[^<>]*)?/?>", " ", text, flags=re.I)
    names = set()
    for part in re.split(r"[,·]", re.split(r"[/;|]", text, maxsplit=1)[0]):
        if _TRANSLATOR_PART_RE.search(part.strip()):
            continue
        name = normalize_author(part)
        if len(name) >= 2:
            names.add(name)
    return names


def _group_author(title: str, value) -> str:
    author = normalize_author(value)
    team = bool(re.search(r"제작(?:팀|진)$", normalize_text(_primary_author(value))))
    # "KBS 명견만리 제작팀" on 명견만리: 공존의 시대 편 is KBS's team, like "KBS 제작진".
    for size in range(len(title), 1, -1):
        at = author.find(title[:size])
        if at > 0:
            rest = author[:at] + author[at + size:]
            if len(rest) >= 2 and (team or rest.isascii()):
                return rest
            break
    return author


def _house_key(publisher) -> str:
    return normalize_text(re.sub(r"\(주\)|㈜|주식회사|\(사\)|사단법인|\(재\)|재단법인", "", str(publisher or "")))


def result_group_key(item: dict) -> str:
    title = normalize_title_for_group(item.get("title"))
    author = _group_author(title, item.get("author")) if title else normalize_author(item.get("author"))
    house = _house_key(item.get("publisher"))
    if title and author and house and _unnamed_team(author):
        # '편집부' at 다락원 and '편집부' at 북토피아 are two writers: a team with no house in its name is
        # one per publisher. '미디어Q 편집부' names its house already, however the publisher is spelled.
        author = f"{author}@{house}"
    if title and author:
        return f"meta:{title}|{author}"
    isbn = normalize_text(item.get("isbn"))
    if isbn:
        return f"isbn:{isbn}"
    return "meta:{title}|{author}|{publisher}".format(
        title=title,
        author=author,
        publisher=normalize_text(item.get("publisher")),
    )


def platform_bucket(platform: str) -> str:
    if platform in {"Kyobo", "Kyobo_New"}:
        return "kyobo"
    if platform == "YES24":
        return "yes24"
    return "other"


def _publishers_agree(left: set, right: set) -> bool:
    if not left or not right:
        return True
    return any(a == b or (min(len(a), len(b)) >= 3 and (a in b or b in a)) for a in left for b in right)


def _coauthor_key_map(items: list) -> dict:
    """Same title, same publisher, and one card's author is listed among the
    other's coauthors ('최재천' / '장하준, 최재천, …'): one book. The card with
    more libraries keeps its key; the other key becomes its alias."""
    keys_by_title = {}
    for item in items:
        key = item["_key"]
        if key.startswith("meta:") and key.count("|") == 1:
            keys_by_title.setdefault(key.split("|", 1)[0], set()).add(key)
    shared = {key for keys in keys_by_title.values() if len(keys) > 1 for key in keys}
    if not shared:
        return {}
    info = {}
    for item in items:
        key = item["_key"]
        if key not in shared:
            continue
        entry = info.setdefault(key, {"names": set(), "publishers": set(), "libraries": set()})
        entry["names"] |= author_names(item.get("author"))
        publisher = normalize_text(item.get("publisher"))
        if publisher:
            entry["publishers"].add(publisher)
        entry["libraries"].add(item.get("library_code") or item.get("library_name") or "")
    by_title = {}
    for key in info:
        by_title.setdefault(key.split("|", 1)[0], []).append(key)
    canonical = {}

    def root(key):
        while key in canonical:
            key = canonical[key]
        return key

    for keys in by_title.values():
        if len(keys) < 2:
            continue
        keys.sort(key=lambda k: (-len(info[k]["libraries"]), k))
        for index, key in enumerate(keys):
            author = key.split("|", 1)[1]
            for other in keys[:index]:
                other_author = other.split("|", 1)[1]
                if ((author in info[other]["names"] or other_author in info[key]["names"])
                        and _publishers_agree(info[key]["publishers"], info[other]["publishers"])):
                    canonical[key] = root(other)
                    break
    return {key: root(key) for key in canonical}


def _edition_for(entry: dict, publisher: str) -> dict:
    """One card can hold several editions of a book (same title and author, other publishers). Records
    whose publishers agree ('열린책들' / '(주)열린책들') are one edition."""
    norm = normalize_text(publisher)
    editions = entry["_editions"]
    for edition in editions:
        other = edition["norm"]
        if other == norm or (norm and other and min(len(norm), len(other)) >= 3 and (norm in other or other in norm)):
            return edition
    edition = {"norm": norm, "publishers": {}, "titles": {}, "authors": {}, "libraries": set(), "candidates": []}
    editions.append(edition)
    return edition


def _most_common(counts: dict) -> str:
    # The most libraries' spelling; ties go to the shorter, then the first in order: never to who answered first.
    return min(counts, key=lambda value: (-counts[value], len(value), value)) if counts else ""


def _settle_representative(entry: dict) -> None:
    """The card's title, publisher and cover come from the edition most libraries hold (ties: publisher
    order), so the same search shows the same card every time (12-18: '어린 왕자' showed 산호와진주,
    사랑을 전수해 or 미르북스 depending on which library answered first)."""
    editions = entry.pop("_editions", [])
    named = [edition for edition in editions if edition["norm"]]
    # '외 N개 판' counts the publishers the library list shows (one row per library), spelled alike
    # as one, so N + 1 is always what the reader can count in the list.
    shown = []
    for library in entry.get("libraries") or []:
        norm = normalize_text(library.get("edition_publisher"))
        if norm and not any(other == norm or (min(len(norm), len(other)) >= 3 and (norm in other or other in norm)) for other in shown):
            shown.append(norm)
    entry["edition_count"] = len(shown)
    pool = named or editions
    if not pool:
        return
    lead = min(pool, key=lambda edition: (-len(edition["libraries"]), edition["norm"]))
    if lead["titles"]:
        entry["title"] = _most_common(lead["titles"])
    if lead["publishers"]:
        entry["publisher"] = _most_common(lead["publishers"])
    if lead["authors"]:
        # The lead edition's own spelling of the writer ('생텍쥐페리' or '앙투안 드 생텍쥐페리'); ties go
        # to the fuller name, then alphabetical.
        counts = lead["authors"]
        entry["author"] = min(counts, key=lambda value: (-counts[value], -_author_display_quality(value), -len(value), value))
    own = compact_cover_candidates(lead["candidates"])
    if own:
        own_urls = {candidate["url"] for candidate in own}
        rest = [candidate for candidate in entry.get("image_candidates") or [] if candidate.get("url") not in own_urls]
        entry["image_candidates"] = (own + rest)[:8]
        entry["image_url"] = own[0]["url"]


_LATIN_INITIAL_RE = re.compile(r"^[a-z]$")
# Not a person's name: a team, a house or a role. Such names never join by words ('편집부' is not
# '다락원 편집부'; every house has its own).
_NON_PERSON_WORDS = {"편집", "엮음", "글", "그림", "기획", "구성", "감수", "원작", "각색", "번역", "옮김", "지음"}
_NON_PERSON_TAIL_RE = re.compile(
    r"(?:편집부|편집팀|편집실|편집진|편집위원회|위원회|연구소|연구회|연구원|협회|재단|학회|교실|제작팀|제작진|기획팀|"
    r"출판사|출판부|출판|북스|미디어|컴퍼니|스튜디오|콘텐츠|editorial|editors|press|books)$"
)


def _unnamed_team(author: str) -> bool:
    """'편집부', '편집위원회', '기획' — a team or role with nothing before it to say whose."""
    if author in _NON_PERSON_WORDS:
        return True
    match = _NON_PERSON_TAIL_RE.search(author)
    return bool(match) and len(author[:match.start()]) < 2


def _is_person_name(tokens) -> bool:
    return bool(tokens) and not any(token in _NON_PERSON_WORDS or _NON_PERSON_TAIL_RE.search(token) for token in tokens)


def _name_tokens(value) -> list:
    """The author's name in words, without roles or brackets: '앙투안 드 생텍쥐페리 (지은이)' ->
    ['앙투안', '드', '생텍쥐페리']."""
    return [normalize_text(token) for token in _comparable_author(value).split() if normalize_text(token)]


def _author_variant_key_map(items: list) -> dict:
    """Same title, the same writer written two ways ('생텍쥐페리' / '앙투안 드 생텍쥐페리'): one card.

    Only names written in words (foreign names) join, never a one-word Korean name:
    - two long forms join when their first and last words match ('어니스트 헤밍웨이' /
      '어니스트 밀러 헤밍웨이');
    - a bare last name ('헤밍웨이') joins the long form whose last word it is, only when that writer
      holds at least twice the libraries of any other writer with that last name on this title
      ('제임스 헤밍웨이' stays apart, and so does a bare name with no clear owner);
    - '김영하' and '김영수' share no word, so they never join; neither does an initial ('E. 헤밍웨이').
    The key with the most libraries keeps its key; the others become its aliases."""
    info = {}
    for item in items:
        key = item["_key"]
        if not key.startswith("meta:") or key.count("|") != 1:
            continue
        title, author = key[5:].split("|", 1)
        tokens = _name_tokens(item.get("author"))
        if "".join(tokens) != author or not _is_person_name(tokens):
            # The key's author was shortened against the title (team names), or is a team, a house or
            # a role rather than a person: leave it alone.
            continue
        entry = info.setdefault(key, {"title": title, "tokens": tokens, "libraries": set()})
        entry["libraries"].add(item.get("library_code") or item.get("library_name") or "")
    by_title = {}
    for key, entry in info.items():
        by_title.setdefault(entry["title"], []).append(key)

    def long_form(tokens):
        return (len(tokens) >= 2 and len(tokens[-1]) >= 2 and len(tokens[0]) >= 2
                and not _LATIN_INITIAL_RE.match(tokens[0]))

    mapping = {}
    for keys in by_title.values():
        if len(keys) < 2:
            continue
        clusters = {}
        for key in keys:
            tokens = info[key]["tokens"]
            if long_form(tokens):
                clusters.setdefault((tokens[0], tokens[-1]), []).append(key)
        groups = [members for members in clusters.values()]
        for key in keys:
            tokens = info[key]["tokens"]
            if len(tokens) != 1 or len(tokens[0]) < 2:
                continue
            owners = [members for (first, last), members in clusters.items() if last == tokens[0]]
            if not owners:
                continue
            sizes = sorted((len(set().union(*(info[k]["libraries"] for k in members))), members) for members in owners)
            top_size, top = sizes[-1]
            runner_up = sizes[-2][0] if len(sizes) > 1 else 0
            if top_size >= 2 * runner_up:
                top.append(key)
        for members in groups:
            if len(members) < 2:
                continue
            members.sort(key=lambda k: (-len(info[k]["libraries"]), k))
            for key in members[1:]:
                mapping[key] = members[0]
    return mapping


def merge_live_results(results):
    grouped = {}
    items = []
    for result in results:
        item = result.as_dict() if hasattr(result, "as_dict") else dict(result)
        if not (item.get("title") or "").strip():
            continue
        item["_key"] = result_group_key(item)
        items.append(item)
    variants = _author_variant_key_map(items)
    coauthors = _coauthor_key_map([{**item, "_key": variants.get(item["_key"], item["_key"])} for item in items])
    key_map = {}
    for item in items:
        own = item["_key"]
        final = coauthors.get(variants.get(own, own), variants.get(own, own))
        if final != own:
            key_map[own] = final
    for item in items:
        title = (item.get("title") or "").strip()
        author_display = clean_author_display(item.get("author")) or item.get("author") or ""
        own_key = item.pop("_key")
        key = key_map.get(own_key, own_key)
        entry = grouped.get(key)
        item_candidates = cover_candidates_for_item(item)
        if not entry:
            entry = {
                # Stable across early and full answers, so the page can match cards.
                "group_key": key,
                "book_id": None,
                "title": title,
                "author": author_display,
                "_author_is_own": own_key == key,
                "publisher": item.get("publisher") or "",
                "image_url": best_cover_url(item_candidates, item.get("image_url") or ""),
                "image_candidates": item_candidates,
                "counts": {"kyobo": 0, "yes24": 0, "other": 0, "total": 0},
                "libraries": [],
                "_seen_library_codes": set(),
                "_editions": [],
            }
            grouped[key] = entry
        if own_key != key:
            # An early answer may have shown this book under its own key.
            aliases = entry.setdefault("group_aliases", [])
            if own_key not in aliases:
                aliases.append(own_key)

        if item_candidates:
            entry["image_candidates"] = compact_cover_candidates(
                (entry.get("image_candidates") or []) + item_candidates
            )
            entry["image_url"] = best_cover_url(entry.get("image_candidates") or [], entry.get("image_url") or "")
        # A merged coauthor card keeps its own first author, so the detail page finds the same book.
        if item.get("author") and (
            not entry.get("author")
            or (own_key == key and not entry.get("_author_is_own"))
            or (own_key == key and _author_display_quality(author_display) > _author_display_quality(entry.get("author")))
        ):
            entry["author"] = author_display
            entry["_author_is_own"] = own_key == key
        if not entry.get("publisher") and item.get("publisher"):
            entry["publisher"] = item.get("publisher") or ""

        library_code = item.get("library_code") or item.get("library_name") or ""
        edition = _edition_for(entry, item.get("publisher") or "")
        if item.get("publisher"):
            edition["publishers"][item["publisher"]] = edition["publishers"].get(item["publisher"], 0) + 1
        edition["titles"][title] = edition["titles"].get(title, 0) + 1
        if author_display and variants.get(own_key, own_key) == key:
            # The writer as this edition spells it; a coauthor's record keeps the card's first author.
            edition["authors"][author_display] = edition["authors"].get(author_display, 0) + 1
        edition["libraries"].add(library_code)
        edition["candidates"].extend(item_candidates)
        if library_code and library_code in entry["_seen_library_codes"]:
            # Two copies of one book at one library: keep the numbers only when they agree,
            # so a second record can never make an unknown library look out.
            for library in entry["libraries"]:
                if library.get("code") == (item.get("library_code") or "") and library.get("loan") != item.get("loan"):
                    library.pop("loan", None)
        if library_code and library_code not in entry["_seen_library_codes"]:
            entry["_seen_library_codes"].add(library_code)
            bucket = platform_bucket(item.get("platform") or "")
            entry["counts"][bucket] += 1
            entry["counts"]["total"] += 1
            entry["libraries"].append(
                {
                    "code": item.get("library_code") or "",
                    "name": item.get("library_name") or "",
                    "short": item.get("library_short") or item.get("library_name") or "",
                    "platform_code": item.get("platform") or "",
                    "provider": item.get("provider") or "",
                    "service_type": item.get("service_type") or "",
                    "homepage_url": item.get("homepage_url") or "",
                    "detail_url": item.get("detail_url") or "",
                    "edition_publisher": item.get("publisher") or "",
                    **(item.get("identifiers") or {}),
                    **({"loan": dict(item["loan"])} if item.get("loan") else {}),
                }
            )

    merged = []
    for entry in grouped.values():
        entry.pop("_seen_library_codes", None)
        entry.pop("_author_is_own", None)
        _settle_representative(entry)
        params = {
            "title": entry.get("title") or "",
            "author": entry.get("author") or "",
            "publisher": entry.get("publisher") or "",
        }
        entry["live_detail_url"] = f"/live_book?{urlencode(params)}"
        merged.append(entry)
    merged.sort(key=lambda x: (-int(x["counts"].get("total") or 0), x.get("title") or ""))
    return merged
