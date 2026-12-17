"""One-off reachability probe for an isolated icn1 preview. Never merged to main.

Fixed targets only; no user-supplied URL, header or query crosses this endpoint.
"""
import os
import socket
import ssl
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

from flask import jsonify

QUERY = "불편한 편의점"
KYOBO = {"platform": "Kyobo_New", "service_type": "Owned"}
TARGETS = [
    ("seongdong_bookcube", "https://ebook.sdlib.or.kr/FxLibrary/", "bookcube", "seongdong", None),
    ("seongdong_kyobo444", "https://ebook.sdlib.or.kr:444/elibrary-front/main.ink", "kyobo", None,
     {**KYOBO, "homepage_url": "https://ebook.sdlib.or.kr:444/",
      "total_count_url": "https://ebook.sdlib.or.kr:444/elibrary-front/content/contentList.ink?cttsDvsnCode=001"}),
    ("songpa_yes24", "https://ebook.splib.or.kr/", "yes24", "songpa_owned", None),
    ("songpa_kyobo446", "https://ebook.splib.or.kr:446/elibrary-front/main.ink", "kyobo", None,
     {**KYOBO, "homepage_url": "https://ebook.splib.or.kr:446/",
      "total_count_url": "https://ebook.splib.or.kr:446/elibrary-front/content/contentList.ink?cttsDvsnCode=001"}),
    # Controls: known-good Kyobo :446 host, and a host production already relays.
    ("control_gwangjin446", "https://ebook.gwangjinlib.seoul.kr:446/", "kyobo", "gwangjin", None),
    ("control_seongbuk", "https://elibrary.sblib.seoul.kr/", "kyobo", "seongbuk", None),
]


def _phases(url, budget=7.0):
    u = urlparse(url)
    port = u.port or 443
    out = {}
    t = time.monotonic()
    try:
        infos = socket.getaddrinfo(u.hostname, port, type=socket.SOCK_STREAM)
        out["dns_ms"] = round((time.monotonic() - t) * 1000)
        addr = infos[0][4]
    except Exception as e:  # noqa: BLE001
        out["dns_error"] = type(e).__name__
        return out
    t = time.monotonic()
    sock = socket.socket(infos[0][0], socket.SOCK_STREAM)
    sock.settimeout(budget)
    try:
        sock.connect(addr)
        out["tcp_ms"] = round((time.monotonic() - t) * 1000)
    except Exception as e:  # noqa: BLE001
        out["tcp_error"] = type(e).__name__
        out["tcp_ms"] = round((time.monotonic() - t) * 1000)
        sock.close()
        return out
    t = time.monotonic()
    try:
        tls = ssl.create_default_context().wrap_socket(sock, server_hostname=u.hostname)
        out["tls_ms"] = round((time.monotonic() - t) * 1000)
        out["tls_version"] = tls.version()
        tls.close()
    except Exception as e:  # noqa: BLE001
        out["tls_error"] = type(e).__name__
        out["tls_ms"] = round((time.monotonic() - t) * 1000)
        sock.close()
    return out


def _search(kind, code, cfg):
    from config import LIBRARIES
    from live_search.connectors.bookcube import BookcubeConnector
    from live_search.connectors.kyobo import KyoboNewConnector
    from live_search.connectors.yes24 import Yes24Connector
    conn = {"bookcube": BookcubeConnector, "kyobo": KyoboNewConnector, "yes24": Yes24Connector}[kind]()
    config = cfg or LIBRARIES[code]
    t = time.monotonic()
    try:
        rows = conn.search_library(code or "probe", config, QUERY, "title_author", 20, 7.0)
        return {"search_ms": round((time.monotonic() - t) * 1000), "count": len(rows),
                "match": any((r.title or "").replace(" ", "") == QUERY.replace(" ", "") for r in rows)}
    except Exception as e:  # noqa: BLE001
        return {"search_ms": round((time.monotonic() - t) * 1000), "search_error": type(e).__name__}


def _one(target):
    name, url, kind, code, cfg = target
    row = {"target": name}
    row.update(_phases(url))
    if "tcp_error" not in row and "dns_error" not in row:
        row.update(_search(kind, code, cfg))
    return row


def register(app):
    @app.route("/internal/icn1-probe")
    def icn1_probe():  # pragma: no cover - preview-only
        started = time.monotonic()
        with ThreadPoolExecutor(max_workers=len(TARGETS)) as pool:
            rows = list(pool.map(_one, TARGETS))
        return jsonify({"region": os.environ.get("VERCEL_REGION", "unknown"),
                        "total_ms": round((time.monotonic() - started) * 1000), "rows": rows})
