"""Command line.

  python -m undercut all                 fetch the house, run the engine, write site/data.json
  python -m undercut fetch --raw raw     only download (raw/items.json, raw/history.json, raw/live.json)
  python -m undercut run --raw raw       only run the engine on files already downloaded

Options: --config config.json --state state --out site/data.json

Prices come from Blizzard when BLIZZARD_CLIENT_ID and BLIZZARD_CLIENT_SECRET are set, else from Umbral.
Umbral's items and history are saved in the state folder, and that copy is used when Umbral is down.
"""
import argparse
import calendar
import json
import os
import sys
import time

from . import engine, state
from .engine import DAY, HOUR
from .fetch import fetch_blizzard, fetch_house


def load_cfg(path):
    with open(path) as f:
        cfg = json.load(f)
    cfg["raid_ts"] = calendar.timegm(time.strptime(cfg["raid"]["day"], "%Y-%m-%d"))
    return cfg


def unwrap(d):
    """Accept a plain API answer, or a scrape result that wraps it in rawHtml."""
    if isinstance(d, dict) and isinstance(d.get("rawHtml"), str):
        return json.loads(d["rawHtml"])
    return d


def run(cfg, items, history, state_dir, out_path, live=None):
    """One hourly pass. `live` is dict(ts, prices) from Blizzard; it is used when at least as new as Umbral's scan."""
    R = cfg["rules"]
    rows = engine.parse_items(items)
    hist = {int(k): v for k, v in history["items"].items()}
    days = history["days"]
    umbral_ts = int(items.get("ts") or items.get("scanned") or time.time())
    snaps = state.Snapshots(state.load_json(os.path.join(state_dir, "snapshots.json"), {}))
    log = state.load_json(os.path.join(state_dir, "calls.json"), {"calls": []})["calls"]

    now, source = umbral_ts, "umbral"
    if live and live["ts"] >= umbral_ts:
        now, source = live["ts"], "blizzard"
        rows = engine.apply_live(rows, {int(k): v for k, v in live["prices"].items()})
        if now - umbral_ts > HOUR:  # Umbral's 24h change is stale; take it from our own scans
            for iid, it in rows.items():
                old = snaps.mkt_near(iid, now - DAY, 2 * HOUR)
                it["chg24"] = round((it["mkt"] / old - 1) * 100, 1) if old and it["mkt"] else None

    by_name = {}
    for it in rows.values():
        by_name.setdefault(it["name"].lower(), it["id"])
    watch = {by_name.get(n.lower()) for n, _ in cfg["raid"]["items"]} | {int(i) for i in cfg["caps"]["by_id"]}
    keep_ids = {i for i, it in rows.items() if it["spd"] >= R["snapshot_min_spd"]} | (watch - {None})

    new_scan = snaps.add(now, rows, keep_ids, R["keep_hours"])
    tabs = engine.classify(rows, hist, snaps.hourly, now, R)
    added = state.log_calls(log, tabs, now, R) if new_scan else 0
    phase, raid = engine.raid_calls(rows, hist, by_name, cfg, now, R)
    caps = engine.cap_calls(rows, hist, by_name, cfg, R)
    backtest = engine.backtest(rows, hist, days, R)
    record = state.live_record(log, snaps, hist, days, rows, now, R)

    used = {c["id"] for t in tabs.values() for c in t} | {r["id"] for r in raid if r.get("id")} | {r["id"] for r in caps}
    used |= {r["id"] for r in backtest["rows"]} | {r["id"] for r in record["rows"]}
    series = {i: [[d[0], d[1]] if d else None for d in (hist.get(i) or [])] for i in used}
    tab_ids = {c["id"] for t in tabs.values() for c in t}
    hourly = {i: [[t, m] for t, m in snaps.hourly(i)] for i in tab_ids}

    out = dict(generated=int(time.time()), scanned=now, house=cfg["house"]["id"], label=cfg["house"]["label"],
               region=cfg["house"]["region"], days=days, hours=len(snaps.ts), rules=R, phase=phase,
               raid_day=cfg["raid_ts"], counts={k: len(v) for k, v in tabs.items()}, tabs=tabs, raid=raid, caps=caps,
               record=backtest, live=record, series=series, hourly=hourly, new_calls=added,
               source=dict(prices=source, umbral=umbral_ts),
               credit="Data by Umbral Market", home="https://umbralmarket.com/forever")
    state.save_json(os.path.join(state_dir, "snapshots.json"), snaps.dump())
    state.save_json(os.path.join(state_dir, "calls.json"), {"calls": log})
    state.save_json(out_path, out)
    return dict(scan=now, prices=source, umbral=umbral_ts, new_scan=new_scan, hours=len(snaps.ts),
                counts=out["counts"], new_calls=added,
                live=dict(calls=record["calls"], closed=record["closed"], rate=record["rate"]),
                backtest=dict(closed=backtest["closed"], rate=backtest["rate"], medret=backtest["medret"]))


def main(argv=None):
    p = argparse.ArgumentParser(prog="undercut")
    p.add_argument("cmd", choices=["all", "fetch", "run"])
    p.add_argument("--config", default="config.json")
    p.add_argument("--raw", default="raw")
    p.add_argument("--state", default="state")
    p.add_argument("--out", default="site/data.json")
    a = p.parse_args(argv)
    cfg = load_cfg(a.config)
    raw = lambda f: os.path.join(a.raw, f)
    if a.cmd in ("all", "fetch"):
        live = fetch_live(cfg["house"])
        items, history = fetch_umbral(cfg["house"], a.state, live)
        state.save_json(raw("items.json"), items)
        state.save_json(raw("history.json"), history)
        if live:
            state.save_json(raw("live.json"), live)
        if a.cmd == "fetch":
            return
    else:
        items = unwrap(state.load_json(raw("items.json"), None))
        history = unwrap(state.load_json(raw("history.json"), None))
        live = state.load_json(raw("live.json"), None)
        if items is None or history is None:
            sys.exit(f"missing {a.raw}/items.json or {a.raw}/history.json")
    print(json.dumps(run(cfg, items, history, a.state, a.out, live)))


def fetch_live(house):
    """Blizzard's listings priced per item, or None without keys or when Blizzard fails."""
    cid, secret = os.environ.get("BLIZZARD_CLIENT_ID"), os.environ.get("BLIZZARD_CLIENT_SECRET")
    if not (cid and secret):
        print("No Blizzard keys; prices from Umbral.", file=sys.stderr)
        return None
    try:
        b = fetch_blizzard(house, cid, secret)
    except Exception as e:
        print(f"Blizzard failed, prices from Umbral: {e}", file=sys.stderr)
        return None
    return dict(ts=b["ts"], modified=b["modified"], prices=engine.blizzard_prices(b["auctions"], b["commodities"]))


def fetch_umbral(house, state_dir, live):
    """Umbral's items and history, saved to the state folder. If Umbral fails, the saved copy (needs Blizzard prices).

    When the saved copy already covers Blizzard's scan hour, Umbral is not asked again (one request per house per hour).
    """
    keep = lambda f: os.path.join(state_dir, f)
    if live:
        items, history = state.load_json(keep("umbral_items.json"), None), state.load_json(keep("umbral_history.json"), None)
        if items and history and items.get("ts", 0) >= live["ts"]:
            return items, history
    try:
        items, history = fetch_house(house)
    except Exception as e:
        items, history = state.load_json(keep("umbral_items.json"), None), state.load_json(keep("umbral_history.json"), None)
        if not (live and items and history):
            raise
        print(f"Umbral failed, using its saved copy from {time.strftime('%Y-%m-%d %H:%MZ', time.gmtime(items['ts']))}: {e}",
              file=sys.stderr)
        return items, history
    state.save_json(keep("umbral_items.json"), items)
    state.save_json(keep("umbral_history.json"), history)
    return items, history


if __name__ == "__main__":
    main()
