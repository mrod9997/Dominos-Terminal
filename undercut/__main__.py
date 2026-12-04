"""Command line.

  python -m undercut all                 fetch the house, run the engine, write site/data.json
  python -m undercut fetch --raw raw     only download (raw/items.json, raw/history.json)
  python -m undercut run --raw raw       only run the engine on files already downloaded

Options: --config config.json --state state --out site/data.json
"""
import argparse
import calendar
import json
import os
import sys
import time

from . import engine, state
from .fetch import fetch_house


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


def run(cfg, items, history, state_dir, out_path):
    R = cfg["rules"]
    rows = engine.parse_items(items)
    hist = {int(k): v for k, v in history["items"].items()}
    days = history["days"]
    now = int(items.get("ts") or items.get("scanned") or time.time())
    snaps = state.Snapshots(state.load_json(os.path.join(state_dir, "snapshots.json"), {}))
    log = state.load_json(os.path.join(state_dir, "calls.json"), {"calls": []})["calls"]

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
    live = state.live_record(log, snaps, hist, days, rows, now, R)

    used = {c["id"] for t in tabs.values() for c in t} | {r["id"] for r in raid if r.get("id")} | {r["id"] for r in caps}
    used |= {r["id"] for r in backtest["rows"]} | {r["id"] for r in live["rows"]}
    series = {i: [[d[0], d[1]] if d else None for d in (hist.get(i) or [])] for i in used}
    tab_ids = {c["id"] for t in tabs.values() for c in t}
    hourly = {i: [[t, m] for t, m in snaps.hourly(i)] for i in tab_ids}

    out = dict(generated=int(time.time()), scanned=now, house=cfg["house"]["id"], label=cfg["house"]["label"],
               region=cfg["house"]["region"], days=days, hours=len(snaps.ts), rules=R, phase=phase,
               raid_day=cfg["raid_ts"], counts={k: len(v) for k, v in tabs.items()}, tabs=tabs, raid=raid, caps=caps,
               record=backtest, live=live, series=series, hourly=hourly, new_calls=added,
               credit="Data by Umbral Market", home="https://umbralmarket.com/forever")
    state.save_json(os.path.join(state_dir, "snapshots.json"), snaps.dump())
    state.save_json(os.path.join(state_dir, "calls.json"), {"calls": log})
    state.save_json(out_path, out)
    return dict(scan=now, new_scan=new_scan, hours=len(snaps.ts), counts=out["counts"], new_calls=added,
                live=dict(calls=live["calls"], closed=live["closed"], rate=live["rate"]),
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
    if a.cmd in ("all", "fetch"):
        items, history = fetch_house(cfg["house"])
        state.save_json(os.path.join(a.raw, "items.json"), items)
        state.save_json(os.path.join(a.raw, "history.json"), history)
        if a.cmd == "fetch":
            return
    else:
        items = unwrap(state.load_json(os.path.join(a.raw, "items.json"), None))
        history = unwrap(state.load_json(os.path.join(a.raw, "history.json"), None))
        if items is None or history is None:
            sys.exit(f"missing {a.raw}/items.json or {a.raw}/history.json")
    print(json.dumps(run(cfg, items, history, a.state, a.out)))


if __name__ == "__main__":
    main()
