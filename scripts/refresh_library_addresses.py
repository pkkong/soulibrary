"""Record the current address of every library host in web/data/library_addresses.json.

The live search falls back to these only when a name lookup fails for a moment and the address
then passes a certificate check for the host (web/utils/dns_fallback.py). This script only asks
DNS; it sends nothing to the libraries. Run it when a library moves, or every few months.

  python scripts/refresh_library_addresses.py            # write the file
  python scripts/refresh_library_addresses.py --check    # print what would change
"""

import argparse
import json
import socket
import sys
import time
from datetime import date
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT_DIR / "web"))

import os  # noqa: E402

os.environ["DNS_FALLBACK"] = "0"  # plain lookups here

from config import LIBRARIES  # noqa: E402
from utils.dns_fallback import ADDRESS_FILE, library_hosts  # noqa: E402


def lookup(host, tries=3):
    for attempt in range(tries):
        try:
            infos = socket.getaddrinfo(host, 443, socket.AF_INET, socket.SOCK_STREAM)
            return sorted({info[4][0] for info in infos})
        except socket.gaierror:
            time.sleep(0.5 * (attempt + 1))
    return []


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    old = {}
    if ADDRESS_FILE.exists():
        old = json.loads(ADDRESS_FILE.read_text(encoding="utf-8")).get("hosts") or {}
    hosts = {}
    for host in sorted(library_hosts(LIBRARIES)):
        found = lookup(host)
        if found:
            hosts[host] = found
        elif old.get(host):
            hosts[host] = old[host]
            print(f"kept old address (lookup failed): {host}")
        if old.get(host) and found and old[host] != found:
            print(f"changed: {host} {old[host]} -> {found}")
    if args.check:
        print(f"{len(hosts)} hosts")
        return
    data = {"checked": date.today().isoformat(),
            "note": "Library host addresses for a momentary DNS failure; see web/utils/dns_fallback.py.",
            "hosts": hosts}
    ADDRESS_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"wrote {len(hosts)} hosts to {ADDRESS_FILE.relative_to(ROOT_DIR)}")


if __name__ == "__main__":
    main()
