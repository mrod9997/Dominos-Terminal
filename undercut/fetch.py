"""Downloads. The only code that touches the network.

Blizzard's Game Data API (needs BLIZZARD_CLIENT_ID and BLIZZARD_CLIENT_SECRET): every listing in the house.
TradeSkillMaster's public region file: sold per day, sale rate and average sale price, updated about daily.
Umbral Market's free API: item names, TSM sales figures and daily price history, plus its own hourly scan.

TSM terms: https://tradeskillmaster.com/public-data
  - credit "Pricing data from TradeSkillMaster" with a link to tradeskillmaster.com (the site does)
  - download each file at most once per update (requests are conditional, so unchanged files aren't resent)

Umbral terms: https://umbralmarket.com/forever/developers#terms
  - show a visible "Data by Umbral Market" link wherever prices are shown (the site does)
  - link item names to https://umbralmarket.com/forever/item/{id} (the site does)
  - one request per house per hour is enough; name the tool in the User-Agent
"""
import base64
import csv
import datetime
import email.utils
import gzip
import io
import json
import time
import urllib.error
import urllib.request

BASE = "https://umbralmarket.com/api/forever/v1"
TSM = "https://public-data.tradeskillmaster.com"
UA = "Undercut/1.0 (guild auction calls; https://github.com/mrod9997/Dominos-Terminal)"


def get_json(url, tries=3, headers=None, data=None, meta=False):
    """GET (or POST with `data`) and parse JSON. With meta=True, return (body, response headers)."""
    for attempt in range(tries):
        h = {"User-Agent": UA, "Accept-Encoding": "gzip", "Accept": "application/json", **(headers or {})}
        req = urllib.request.Request(url, headers=h, data=data)
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                body = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    body = gzip.decompress(body)
                body = json.loads(body)
                return (body, r.headers) if meta else body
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


def fetch_tsm_region(region, modified=None):
    """TSM's WoW Forever region file as dict(modified, ts, items={id: [sold_per_day, sale_rate, avg_sale]}).

    Returns None when the file hasn't changed since `modified` (its Last-Modified header from the last download).
    ts is TSM's own scan time for the data.
    """
    headers = {"User-Agent": UA, "Accept-Encoding": "gzip"}
    if modified:
        headers["If-Modified-Since"] = modified
    req = urllib.request.Request(f"{TSM}/forever/{region}/region/items.csv", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            body = r.read()
            if r.headers.get("Content-Encoding") == "gzip":
                body = gzip.decompress(body)
            modified = r.headers.get("Last-Modified")
    except urllib.error.HTTPError as e:
        if e.code == 304:
            return None
        raise
    items, ts = {}, 0
    for row in csv.DictReader(io.StringIO(body.decode("utf-8"))):
        items[row["itemId"]] = [float(row["soldPerDay"] or 0), float(row["saleRate"] or 0), int(row["avgSalePrice"] or 0)]
        if not ts and row["updatedAt"]:
            ts = int(datetime.datetime.fromisoformat(row["updatedAt"].replace("Z", "+00:00")).timestamp())
    if not items:
        raise ValueError("TSM region file has no rows")
    return dict(modified=modified, ts=ts, items=items)


def fetch_blizzard(house, client_id, client_secret):
    """Every listing in the house from Blizzard: dict(ts, modified, auctions, commodities).

    ts is Blizzard's publish time rounded down to the hour, the same label Umbral gives that scan.
    """
    basic = base64.b64encode(f"{client_id.strip()}:{client_secret.strip()}".encode()).decode()
    try:
        tok = get_json("https://oauth.battle.net/token", headers={"Authorization": f"Basic {basic}"},
                       data=b"grant_type=client_credentials")["access_token"]
    except urllib.error.HTTPError as e:
        if e.code in (400, 401):
            raise RuntimeError(f"Blizzard rejected the client ID or secret (HTTP {e.code}); check both keys") from e
        raise
    region = house["region"]
    url = f"https://{region}.api.blizzard.com/data/wow/ruleset/{house['ruleset']}/auctions/{house['id']}"
    q = f"?namespace=dynamic-forever-{region}&locale=en_US"
    auth = {"Authorization": f"Bearer {tok}"}
    auctions, hdr = get_json(url + q, headers=auth, meta=True)
    commodities = get_json(url + "/commodities" + q, headers=auth)
    modified = int(email.utils.parsedate_to_datetime(hdr["Last-Modified"]).timestamp())
    return dict(ts=modified // 3600 * 3600, modified=modified, auctions=auctions.get("auctions") or [],
                commodities=commodities.get("auctions") or [])
