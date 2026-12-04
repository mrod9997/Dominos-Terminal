"""Download one auction house from Umbral Market's free API (data from Blizzard, refreshed hourly).

Terms: https://umbralmarket.com/forever/developers#terms
  - show a visible "Data by Umbral Market" link wherever prices are shown (the site does)
  - link item names to https://umbralmarket.com/forever/item/{id} (the site does)
  - one request per house per hour is enough; name the tool in the User-Agent
"""
import gzip
import json
import time
import urllib.error
import urllib.request

BASE = "https://umbralmarket.com/api/forever/v1"
UA = "Undercut/1.0 (guild auction calls; https://github.com/mrod9997/Dominos-Terminal)"


def get_json(url, tries=3):
    for attempt in range(tries):
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Encoding": "gzip", "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                body = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    body = gzip.decompress(body)
                return json.loads(body)
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504) and attempt < tries - 1:
                time.sleep(min(int(e.headers.get("Retry-After") or 30), 120))
                continue
            raise
        except urllib.error.URLError:
            if attempt < tries - 1:
                time.sleep(15)
                continue
            raise


def fetch_house(house):
    region, set_, faction, hid = house["region"], house["set"], house["faction"], house["id"]
    items = get_json(f"{BASE}/items?region={region}&set={set_}&faction={faction}")
    history = get_json(f"{BASE}/history?region={region}&house={hid}")
    if items.get("house") not in (None, hid):
        raise SystemExit(f"Umbral returned house {items.get('house')} but config.json says {hid}")
    return items, history
