"""Command line.

  python -m undercut all                 fetch the house, run the engine, write site/data.json
  python -m undercut fetch --raw raw     only download (raw/items.json, raw/history.json, raw/live.json)
  python -m undercut run --raw raw       only run the engine on files already downloaded
  python -m undercut tune --raw raw      try the threshold grid in config.json on held-out history; changes nothing

Options: --config config.json --state state --out site/data.json

Prices come from Blizzard when BLIZZARD_CLIENT_ID and BLIZZARD_CLIENT_SECRET are set, else from Umbral.
Sales figures come from TSM's public region file when it is at least as new as the copy inside Umbral's data.
Umbral's items and history and TSM's file are saved in the state folder; those copies are used when a source is down.
"""
import argparse
import calendar
import json
import os
import sys
import time

from . import engine, state
from .engine import DAY, HOUR
from .fetch import fetch_blizzard, fetch_house, fetch_tsm_region


def load_cfg(path):
    with open(path) as f:
        cfg = json.load(f)
    cfg["raid_ts"] = calendar.timegm(time.strptime(cfg["raid"]["day"], "%Y-%m-%d"))
    w = cfg.get("weekly")
    if w:
        w["avoid_ts"] = calendar.timegm(time.strptime(w["avoid_until"], "%Y-%m-%d")) + DAY if w.get("avoid_until") else 0
    return cfg


def unwrap(d):
    """Accept a plain API answer, or a scrape result that wraps it in rawHtml."""
    if isinstance(d, dict) and isinstance(d.get("rawHtml"), str):
        return json.loads(d["rawHtml"])
    return d


def run(cfg, items, history, state_dir, out_path, live=None, sales=None):
    """One hourly pass.

    `live` is dict(ts, prices) from Blizzard, used when at least as new as Umbral's scan.
    `sales` is TSM's region file, used when at least as new as the TSM data inside Umbral's items.
    """
    R = cfg["rules"]
    rows = engine.parse_items(items)
    tsm_ts, sales_source = int(items.get("tsm_ts") or 0), "umbral"
    if sales and sales["ts"] >= tsm_ts:
        rows = engine.apply_sales(rows, {int(k): v for k, v in sales["items"].items()})
        tsm_ts, sales_source = sales["ts"], "tsm"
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

    # Units sold since the last hour: Blizzard listings that left the house between two consecutive scans.
    listings = {int(k): v for k, v in (live.get("listings") or {}).items()} if source == "blizzard" else None
    sold = None
    if listings is not None and not snaps.has(now):
        prev = state.load_json(os.path.join(state_dir, "listings.json"), None)
        if prev and prev["ts"] == now - HOUR:
            sold = engine.sold_units({int(k): v for k, v in prev["items"].items()}, listings, R["sold_price_band"])

    new_scan = snaps.add(now, rows, keep_ids, R["keep_hours"], sold)
    house = snaps.house_speed()
    tabs = engine.classify(rows, hist, snaps.hourly, now, R, house)
    added = state.log_calls(log, tabs, now, R) if new_scan else 0
    phase, raid = engine.raid_calls(rows, hist, by_name, cfg, now, R)
    caps = engine.cap_calls(rows, hist, by_name, cfg, R)
    backtest = engine.backtest(rows, hist, days, R)
    record = state.live_record(log, snaps, hist, days, rows, now, R)
    W = cfg.get("weekly")
    weekly = weekly_live = weekly_bt = None
    if W:
        avoiding = now < W.get("avoid_ts", 0)
        weekly = engine.weekly_cycles(rows, hist, days, now, R, W, W.get("avoid", []) if avoiding else ())
        weekly.update(avoid_until=W.get("avoid_until") if avoiding else None, avoid_note=W.get("avoid_note") if avoiding else None,
                      avoid=W.get("avoid", []) if avoiding else [])
        wlog = state.load_json(os.path.join(state_dir, "weekly.json"), {"calls": []})["calls"]
        if new_scan:
            state.log_weekly(wlog, weekly, now, R)
        weekly_live = state.weekly_record(wlog, hist, days, R, W)
        weekly_bt = engine.weekly_backtest(rows, hist, days, R, W)
        state.save_json(os.path.join(state_dir, "weekly.json"), {"calls": wlog})

    used = {c["id"] for t in tabs.values() for c in t} | {r["id"] for r in raid if r.get("id")} | {r["id"] for r in caps}
    if weekly:
        used |= {p["id"] for p in weekly["picks"]} | {p["id"] for p in weekly["paused"]}
    series = {i: [[d[0], d[1]] if d else None for d in (hist.get(i) or [])] for i in used}
    tab_ids = {c["id"] for t in tabs.values() for c in t}
    hourly = {i: [[t, m] for t, m in snaps.hourly(i)] for i in tab_ids}

    out = dict(generated=int(time.time()), scanned=now, house=cfg["house"]["id"], label=cfg["house"]["label"],
               region=cfg["house"]["region"], days=days, hours=len(snaps.ts), rules=R, phase=phase,
               raid_day=cfg["raid_ts"], counts={k: len(v) for k, v in tabs.items()}, tabs=tabs, raid=raid, caps=caps,
               record=backtest, live=record["buys"], live_snipes=record["snipes"], series=series, hourly=hourly,
               new_calls=added, weekly=weekly, weekly_live=weekly_live, weekly_record=weekly_bt,
               source=dict(prices=source, umbral=umbral_ts, sales=sales_source, tsm=tsm_ts),
               credit="Data by Umbral Market", home="https://umbralmarket.com/forever")
    state.save_json(os.path.join(state_dir, "snapshots.json"), snaps.dump())
    state.save_json(os.path.join(state_dir, "calls.json"), {"calls": log})
    if listings is not None and new_scan:
        kept = {str(i): dict(mkt=rows[i]["mkt"], l=listings.get(i, {})) for i in keep_ids if i in rows}
        state.save_json(os.path.join(state_dir, "listings.json"), dict(ts=now, items=kept))
    state.save_json(out_path, out)
    return dict(scan=now, prices=source, umbral=umbral_ts, sales=sales_source, tsm=tsm_ts, new_scan=new_scan,
                hours=len(snaps.ts),
                counts=out["counts"], new_calls=added,
                live={k: dict(calls=v["calls"], closed=v["closed"], rate=v["rate"]) for k, v in record.items()},
                backtest=dict(closed=backtest["closed"], rate=backtest["rate"], medret=backtest["medret"]),
                weekly=dict(picks=len(weekly["picks"]), **weekly["signal"]) if weekly else None)


def main(argv=None):
    p = argparse.ArgumentParser(prog="undercut")
    p.add_argument("cmd", choices=["all", "fetch", "run", "tune"])
    p.add_argument("--config", default="config.json")
    p.add_argument("--raw", default="raw")
    p.add_argument("--state", default="state")
    p.add_argument("--out", default="site/data.json")
    a = p.parse_args(argv)
    cfg = load_cfg(a.config)
    raw = lambda f: os.path.join(a.raw, f)
    if a.cmd in ("all", "fetch"):
        live = fetch_live(cfg["house"])
        sales = fetch_sales(cfg["house"]["region"], a.state)
        items, history = fetch_umbral(cfg["house"], a.state, live)
        state.save_json(raw("items.json"), items)
        state.save_json(raw("history.json"), history)
        if live:
            state.save_json(raw("live.json"), live)
        if sales:
            state.save_json(raw("tsm.json"), sales)
        if a.cmd == "fetch":
            return
    else:
        items = unwrap(state.load_json(raw("items.json"), None))
        history = unwrap(state.load_json(raw("history.json"), None))
        live = state.load_json(raw("live.json"), None)
        sales = state.load_json(raw("tsm.json"), None)
        if items is None or history is None:
            sys.exit(f"missing {a.raw}/items.json or {a.raw}/history.json")
    if a.cmd == "tune":
        print_tune(cfg, items, history, sales)
        return
    print(json.dumps(run(cfg, items, history, a.state, a.out, live, sales)))


def print_tune(cfg, items, history, sales):
    rows = engine.parse_items(items)
    if sales and sales["ts"] >= int(items.get("tsm_ts") or 0):
        rows = engine.apply_sales(rows, {int(k): v for k, v in sales["items"].items()})
    T = cfg["tune"]
    res = engine.tune(rows, {int(k): v for k, v in history["items"].items()}, history["days"], cfg["rules"],
                      T["grid"], T["split"], T["min_trades"])
    day = lambda t: time.strftime("%b %d", time.gmtime(t)) if t else "?"
    print(f"{res['days']} days of history, {res['combos']} combinations. Train: even item ids, {res['train_days']} "
          f"entry days. Held out: odd item ids on those days, and all items on the {res['test_days']} days from "
          f"{day(res['split_day'])}.")
    f = lambda b: (f"{b['trades']:>4} {('%d%%' % round(b['rate'] * 100)) if b['rate'] is not None else 'n/a':>4} "
                   f"{('%+.1f%%' % (b['avg'] * 100)) if b['avg'] is not None else 'n/a':>7}")
    keys = list(T["grid"])
    print(f"{'':5}{'  '.join(f'{k:>8}' for k in keys)}   {'train':>17}   {'other items':>17}   {'later days':>17}")
    print(f"{'':5}{'  '.join(' ' * 8 for _ in keys)}   {'n  won     avg':>17}   {'n  won     avg':>17}   {'n  won     avg':>17}")

    def show(tag, r):
        p = "  ".join(f"{r['params'][k]:>8}" for k in keys)
        print(f"{tag:5}{p}   {f(r['train']):>17}   {f(r['items']):>17}   {f(r['days']):>17}")

    show("now", res["current"])
    for i, r in enumerate(res["ranked"][:T.get("show", 8)], 1):
        show(f"#{i}", r)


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
    return dict(ts=b["ts"], modified=b["modified"], prices=engine.blizzard_prices(b["auctions"], b["commodities"]),
                listings=engine.listing_map(b["auctions"], b["commodities"]))


def fetch_sales(region, state_dir):
    """TSM's region file, downloaded only when TSM has published a new one; otherwise the saved copy (or None)."""
    keep = os.path.join(state_dir, "tsm_region.json")
    saved = state.load_json(keep, None)
    try:
        new = fetch_tsm_region(region, saved and saved.get("modified"))
    except Exception as e:
        print(f"TSM failed, sales figures from {'its saved copy' if saved else 'Umbral'}: {e}", file=sys.stderr)
        return saved
    if new:
        state.save_json(keep, new)
        return new
    return saved


def fetch_umbral(house, state_dir, live):
    """Umbral's items and history, saved to the state folder. If Umbral fails, the saved copy (needs Blizzard prices).

    Umbral is asked at most once per clock hour (its terms), and not at all when the saved copy already holds
    the scan for this hour (Blizzard's scan hour, or the current clock hour without Blizzard).
    """
    keep = lambda f: os.path.join(state_dir, f)
    items, history = state.load_json(keep("umbral_items.json"), None), state.load_json(keep("umbral_history.json"), None)
    this_hour = int(time.time()) // HOUR * HOUR
    asked = state.load_json(keep("umbral_asked.json"), {}).get("t", 0)
    if items and history and (items.get("ts", 0) >= (live["ts"] if live else this_hour) or asked >= this_hour):
        return items, history
    state.save_json(keep("umbral_asked.json"), {"t": int(time.time())})
    try:
        items, history = fetch_house(house)
    except Exception as e:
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
