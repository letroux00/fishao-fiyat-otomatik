"""Fetch today's fish market prices from the official Fishao wiki and upload them to this site.

Runs daily in GitHub Actions (.github/workflows/wiki-prices.yml); can also be run by hand:
    FISHAO_SITE_URL=https://fishao-fiyat.onrender.com FISHAO_UPLOAD_KEY=... python scripts/wiki_prices.py

https://www.fishao.net/wiki/market loads all fish prices at once from /wiki/market/__data.json.
"""
import itertools
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from curl_cffi import requests

HERE = Path(__file__).resolve().parent
WIKI_MARKET = "https://www.fishao.net/wiki/market/__data.json"
LAST_FILE = Path(os.environ.get("WIKI_LAST_FILE", HERE / ".wiki-last.json"))
UNCHANGED_RETRIES = 2
UNCHANGED_WAIT_SEC = 15 * 60

# Webshare 10 Proxy Havuzu
PROXIES = [
    "http://jiafwagk:2zdbw74nnc7h@64.137.96.74:6641",
    "http://jiafwagk:2zdbw74nnc7h@198.23.243.226:6361",
    "http://jiafwagk:2zdbw74nnc7h@84.247.60.125:6095",
    "http://jiafwagk:2zdbw74nnc7h@191.96.254.138:6185",
    "http://jiafwagk:2zdbw74nnc7h@198.46.161.42:5092",
    "http://jiafwagk:2zdbw74nnc7h@104.164.49.38:7693",
    "http://jiafwagk:2zdbw74nnc7h@23.26.71.145:5628",
    "http://jiafwagk:2zdbw74nnc7h@45.38.107.97:6014",
    "http://jiafwagk:2zdbw74nnc7h@38.154.185.97:6370",
    "http://jiafwagk:2zdbw74nnc7h@64.137.10.153:5803",
]

BROWSER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "tr-TR,tr;q=0.9,en-US;q=0.8,en;q=0.7",
    "Referer": "https://www.fishao.net/wiki/market",
}

PROXY_CYCLE = itertools.cycle(PROXIES)
CURRENT_PROXY = next(PROXY_CYCLE)

SESSION = requests.Session(impersonate="chrome120")
SESSION.headers.update(BROWSER_HEADERS)
SESSION.proxies = {"http": CURRENT_PROXY, "https": CURRENT_PROXY}


def rotate_proxy():
    global CURRENT_PROXY
    CURRENT_PROXY = next(PROXY_CYCLE)
    SESSION.proxies = {"http": CURRENT_PROXY, "https": CURRENT_PROXY}


def parse_market_prices(page):
    """Parse SvelteKit devalue payload from /wiki/market/__data.json -> {fid: (price, change)}."""
    if not isinstance(page, dict):
        return {}
    for node in reversed(page.get("nodes") or []):
        if not isinstance(node, dict) or node.get("type") != "data":
            continue
        d = node.get("data")
        if not isinstance(d, list) or not d or not isinstance(d[0], dict) or "prices" not in d[0]:
            continue
        prices_idx = d[0]["prices"]
        if not isinstance(prices_idx, int) or not (0 <= prices_idx < len(d)):
            continue
        prices_map = d[prices_idx]
        if not isinstance(prices_map, dict):
            continue
        result = {}
        for fid_str, entry_idx in prices_map.items():
            if not str(fid_str).isdigit():
                continue
            if not isinstance(entry_idx, int) or not (0 <= entry_idx < len(d)):
                continue
            entry = d[entry_idx]
            if not isinstance(entry, dict) or "price" not in entry:
                continue
            p_idx = entry.get("price")
            c_idx = entry.get("change")
            price = d[p_idx] if isinstance(p_idx, int) and 0 <= p_idx < len(d) else None
            change = d[c_idx] if isinstance(c_idx, int) and 0 <= c_idx < len(d) else None
            if isinstance(price, int) and price > 0:
                result[int(fid_str)] = (price, change)
        return result
    return {}


def fetch_market_all():
    """Fetch all fish prices in a single request from /wiki/market/__data.json."""
    last_err = None
    for _ in range(len(PROXIES)):
        try:
            r = SESSION.get(WIKI_MARKET, timeout=20)
            if r.status_code == 200:
                prices = parse_market_prices(r.json())
                if prices:
                    return prices
                last_err = "empty prices payload"
            else:
                last_err = f"HTTP {r.status_code}"
        except Exception as e:
            last_err = f"{type(e).__name__}: {e}"
        rotate_proxy()
        time.sleep(0.5)
    raise RuntimeError(f"Could not fetch market prices ({last_err})")


def fetch_all(fish_list):
    prices = fetch_market_all()
    fish, failed = [], []
    for f in fish_list:
        m = prices.get(f["id"])
        if m:
            fish.append({"id": f["id"], "name": f["en"], "name_tr": f["tr"], "price": m[0], "change": m[1]})
        else:
            failed.append(str(f["id"]))
    print(f"Fetched {len(fish)}/{len(fish_list)} fish prices from /wiki/market.")
    return fish, failed


def upload_to_site(url, key, fish):
    body = json.dumps({"fish": [{"name": f["name"], "name_tr": f["name_tr"], "worth": f["price"]} for f in fish]}).encode()
    headers = {"Content-Type": "application/json", "Authorization": "Bearer " + key}
    upload_session = requests.Session(impersonate="chrome120")
    for attempt in range(3):
        try:
            r = upload_session.post(url + "/api/otomatik-yukle", data=body, headers=headers, timeout=120)
            r.raise_for_status()
            return r.json()
        except Exception as e:
            if attempt == 2:
                sys.exit(f"Site unreachable or upload failed: {e}")
            time.sleep(15)


def main():
    url = os.environ.get("FISHAO_SITE_URL", "").rstrip("/")
    key = os.environ.get("FISHAO_UPLOAD_KEY", "")
    if not url or not key:
        sys.exit("FISHAO_SITE_URL and FISHAO_UPLOAD_KEY are required.")
    fish_list = json.loads((HERE / "wiki_fish.json").read_text(encoding="utf-8"))
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    last = json.loads(LAST_FILE.read_text(encoding="utf-8")) if LAST_FILE.exists() else {}
    before = {int(k): v for k, v in last.get("prices", {}).items()} if last.get("date") != day else {}

    for attempt in range(UNCHANGED_RETRIES + 1):
        fish, failed = fetch_all(fish_list)
        same = bool(before) and all(before.get(f["id"]) == f["price"] for f in fish)
        if not same or attempt == UNCHANGED_RETRIES:
            break
        print(f"All prices equal previous day; wiki may not have turned day yet. Retrying in {UNCHANGED_WAIT_SEC // 60} min.")
        time.sleep(UNCHANGED_WAIT_SEC)
    if not fish:
        sys.exit("No prices from the wiki." + (f" Failed: {', '.join(failed[:10])}" if failed else ""))

    LAST_FILE.parent.mkdir(parents=True, exist_ok=True)
    LAST_FILE.write_text(json.dumps({"date": day, "prices": {f["id"]: f["price"] for f in fish}}), encoding="utf-8")
    changed = sum(1 for f in fish if before.get(f["id"]) not in (None, f["price"]))
    print(f"{len(fish)} fish priced ({day})" + (f"; {changed} changed since previous day." if before else "."))
    if same:
        print("Warning: prices still equal previous day.")
    if failed:
        print(f"Could not fetch {len(failed)} fish: {', '.join(failed[:20])}")

    r = upload_to_site(url, key, fish)
    print(f"Uploaded: {r.get('saved')} fish for {r.get('day')}.")
    if r.get("missed"):
        print(f"Not matched on the site ({len(r['missed'])}): {', '.join(r['missed'])}")


if __name__ == "__main__":
    main()
