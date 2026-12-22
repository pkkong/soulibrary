"""After SHARED_SHELVES_STORAGE=firestore is on: check that the share limit tells visitors apart.

Sends the same small shelf N times (identical content reuses one address, so this writes at most
one shelf) and prints only the status codes. Run it from one network:

  1. python scripts/check_share_limit.py https://soulib-kr.web.app
       expect 201 x10, then 429 (with two servers up, 429 may start a little later)
  2. python scripts/check_share_limit.py https://soulib-kr.web.app --forge
  3. python scripts/check_share_limit.py https://<service>.run.app --forge
       expect 429 straight away: invented X-Forwarded-For entries must not make a new visitor
  4. from another network (e.g. a phone hotspot), step 1 again within the hour
       expect 201: another visitor is not caught by the first one's limit

If step 4 is blocked, the counted entry is a shared proxy, not the visitor: raise
SHARED_SHELVES_CLIENT_HOP by one and repeat. If step 2 or 3 passes, lower it.
The hourly limit per server (SHARED_SHELVES_CREATE_LIMIT_ALL) still caps sharing either way.
"""

import argparse
import json
import secrets
import urllib.error
import urllib.request

BODY = {"list": {"name": "공유 한도 확인"}, "books": [{"title": "프로젝트 헤일메리", "author": "앤디 위어"}]}


def post(base, forge):
    headers = {"Content-Type": "application/json"}
    if forge:
        headers["X-Forwarded-For"] = ".".join(str(secrets.randbelow(200) + 20) for _ in range(4))
    request = urllib.request.Request(base.rstrip("/") + "/api/shelves/share", method="POST", headers=headers,
                                     data=json.dumps(BODY, ensure_ascii=False).encode("utf-8"))
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return response.status
    except urllib.error.HTTPError as exc:
        return exc.code


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("base_url")
    parser.add_argument("--forge", action="store_true", help="add an invented X-Forwarded-For to every request")
    parser.add_argument("--count", type=int, default=25)
    args = parser.parse_args()
    codes = [post(args.base_url, args.forge) for _ in range(args.count)]
    print(" ".join(str(code) for code in codes))
    first_block = next((i + 1 for i, code in enumerate(codes) if code == 429), None)
    print(f"first 429 at request {first_block}" if first_block else "never limited")


if __name__ == "__main__":
    main()
