#!/usr/bin/env python3
"""Check, from wherever this runs, whether each library site can be reached and searched.

Run the same image in two regions (e.g. as a Cloud Run job in Seoul and in the US) and compare:

    python scripts/library_region_probe.py --label seoul --out seoul.json
    python scripts/library_region_probe.py --label us --out us.json
    python scripts/library_region_probe.py --compare seoul.json us.json

For every library it records, per host: DNS, TCP connect, TLS handshake and first byte of a plain
GET /, then one real search through the app's own connector. Only timings and a fixed error
category (the exception class) are kept: no URLs, page text or response bodies.
"""

import argparse
import json
import os
import re
import socket
import ssl
import sys
import time
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "web"))
# Try every library, including ones the app skips as known to be unreachable (e.g. songpa_owned):
# whether they answer from a new region is exactly what this measures.
os.environ["LIVE_SEARCH_KNOWN_UNAVAILABLE"] = os.environ.get("PROBE_KNOWN_UNAVAILABLE", "")

PHASE_TIMEOUT = 8.0
DEFAULT_QUERY = "토지"


def library_hosts(entry):
    hosts = set()
    for value in entry.values():
        if isinstance(value, str):
            match = re.match(r"https?://([^/:]+)", value)
            if match:
                hosts.add(match.group(1))
    return sorted(hosts)


def ms(start):
    return round((time.monotonic() - start) * 1000)


def probe_host(host):
    """Time each connection stage separately, so a block (no TCP) is told apart from a slow page."""
    row = {"host": host}
    start = time.monotonic()
    try:
        address = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)[0][4]
        row["dns_ms"] = ms(start)
        start = time.monotonic()
        sock = socket.create_connection(address[:2], timeout=PHASE_TIMEOUT)
        row["tcp_ms"] = ms(start)
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE  # the app itself does not verify these sites either
        context.minimum_version = ssl.TLSVersion.MINIMUM_SUPPORTED
        context.set_ciphers("DEFAULT:@SECLEVEL=0")  # some library sites still use old TLS settings
        start = time.monotonic()
        tls = context.wrap_socket(sock, server_hostname=host)
        row["tls_ms"] = ms(start)
        start = time.monotonic()
        tls.sendall(f"GET / HTTP/1.1\r\nHost: {host}\r\nUser-Agent: Mozilla/5.0\r\nConnection: close\r\n\r\n".encode())
        status_line = tls.recv(64).split(b"\r\n", 1)[0].decode("latin-1")
        row["first_byte_ms"] = ms(start)
        row["http_status"] = int(status_line.split()[1]) if len(status_line.split()) > 1 else None
        tls.close()
        row["ok"] = True
    except Exception as exc:  # category only
        row["ok"] = False
        row["failed_at"] = next(stage for stage in ("dns_ms", "tcp_ms", "tls_ms", "first_byte_ms") if stage not in row)[:-3]
        row["error"] = type(exc).__name__
        row["after_ms"] = ms(start)
    return row


def probe_library(code, entry, query):
    from live_search.service import live_search

    row = {"code": code, "name": entry.get("name", code), "hosts": [probe_host(h) for h in library_hosts(entry)]}
    start = time.monotonic()
    try:
        payload = live_search(query, "title", libraries_raw=code, limit=5)
        meta = payload.get("meta") or {}
        row["search_ms"] = ms(start)
        row["search_ok"] = bool(meta.get("successful_libraries")) and code not in (meta.get("failed_libraries") or [])
        row["search_total"] = payload.get("total", 0)
        errors = [e for d in meta.get("diagnostics") or [] for e in d.get("errors") or []]
        if errors:
            row["search_error"] = sorted({re.sub(r"\(.*", "", str(e.get("error", "")))[:60].split(":")[0] for e in errors})
    except Exception as exc:
        row["search_ms"] = ms(start)
        row["search_ok"] = False
        row["search_error"] = [type(exc).__name__]
    return row


def run(label, query, workers):
    from config import LIBRARIES

    started = time.time()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        rows = list(pool.map(lambda item: probe_library(item[0], item[1], query), LIBRARIES.items()))
    return {
        "label": label,
        "region_hint": os.environ.get("CLOUD_RUN_REGION") or os.environ.get("VERCEL_REGION") or "",
        "query": query,
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(started)),
        "libraries": len(rows),
        "reachable": sum(all(h["ok"] for h in r["hosts"]) for r in rows),
        "searchable": sum(r["search_ok"] for r in rows),
        "rows": rows,
    }


def compare(path_a, path_b):
    a, b = (json.load(open(p, encoding="utf-8")) for p in (path_a, path_b))
    rows_b = {r["code"]: r for r in b["rows"]}
    print(f"{'library':<24}{a['label']:>18}{b['label']:>18}")
    for ra in a["rows"]:
        rb = rows_b.get(ra["code"], {})

        def cell(r):
            if not r:
                return "-"
            mark = "ok" if r.get("search_ok") else "FAIL"
            blocked = [h["failed_at"] for h in r.get("hosts", []) if not h["ok"]]
            return f"{mark} {r.get('search_ms', 0) / 1000:.1f}s" + (f" ({blocked[0]})" if blocked else "")

        flag = "  <- differs" if bool(ra.get("search_ok")) != bool(rb.get("search_ok")) else ""
        print(f"{ra['code']:<24}{cell(ra):>18}{cell(rb):>18}{flag}")
    print(f"{'searchable':<24}{a['searchable']:>18}{b['searchable']:>18}")
    print(f"{'reachable':<24}{a['reachable']:>18}{b['reachable']:>18}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--label", default=os.environ.get("PROBE_LABEL", "local"))
    parser.add_argument("--query", default=DEFAULT_QUERY)
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--out", help="write JSON here; without it, JSON goes to stdout (job logs)")
    parser.add_argument("--compare", nargs=2, metavar=("A.json", "B.json"))
    args = parser.parse_args()
    if args.compare:
        compare(*args.compare)
        return
    result = run(args.label, args.query, args.workers)
    text = json.dumps(result, ensure_ascii=False, indent=1)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as handle:
            handle.write(text + "\n")
        print(f"{result['label']}: searchable {result['searchable']}/{result['libraries']}, reachable {result['reachable']}/{result['libraries']}")
    else:
        print(text)


if __name__ == "__main__":
    main()
