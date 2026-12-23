"""The call engine. Pure functions: data in, calls out. No network, no files.

Inputs for one auction house:
  items    Umbral /api/forever/v1/items    one row per item: name, TSM sales, and listing prices
  history  Umbral /api/forever/v1/history  daily values per item, up to 90 days
  live     Blizzard's own auction listings, priced by `blizzard_prices`; when newer, these
           replace the listing prices in `items` (see `apply_live`)
plus the engine's own saved state (hourly snapshots and the log of calls it made).
Prices are copper per unit. Rules live in config.json.
"""
import math
import statistics as stx

DAY = 86400
HOUR = 3600


def med(xs):
    xs = [x for x in xs if x]
    return stx.median(xs) if xs else 0


def parse_items(items):
    """Umbral /items answer -> {id: row dict}. Random-suffix variants are skipped."""
    F = {f: i for i, f in enumerate(items["fields"])}
    rows = {}
    for r in items["rows"]:
        if r[F["bkey"]]:
            continue
        g = lambda k: r[F[k]] or 0
        rows[r[F["id"]]] = dict(id=r[F["id"]], name=r[F["name"]], q=r[F["q"]], cls=r[F["cls"]], minp=g("minp"),
                               mkt=g("mkt"), med=g("med"), qty=g("qty"), n=g("n"), chg24=r[F["chg24"]],
                               spd=g("sold_per_day"), sr=g("sale_rate"), avg_sale=g("avg_sale"))
    return rows


def blizzard_prices(auctions, commodities, mkt_share=0.15):
    """Blizzard listings -> {id: dict(minp, mkt, med, qty, n)}, defined as Umbral defines them.

    minp is the lowest buyout per unit; mkt the average of the cheapest 15% of units (count rounded
    half up, at least 1; average rounded down); med the lower median unit price. These match Umbral's
    own numbers exactly on all 5,462 items of the 2026-12-04 20:00 scan.
    Random-suffix variants (bonus lists) and bid-only auctions are skipped.
    """
    by = {}
    for a in auctions:
        if a["item"].get("bonus_lists") or not a.get("buyout"):
            continue
        by.setdefault(a["item"]["id"], []).append((a["buyout"] / a["quantity"], a["quantity"]))
    for a in commodities:
        by.setdefault(a["item"]["id"], []).append((a["unit_price"], a["quantity"]))
    out = {}
    for iid, ls in by.items():
        ls.sort()
        qty = sum(q for _, q in ls)
        want = max(1, math.floor(qty * mkt_share + 0.5))
        got = spent = 0
        for p, q in ls:
            take = min(q, want - got)
            spent += p * take
            got += take
            if got == want:
                break
        ladder, cum = [], 0
        for p, q in ls:
            cum += q
            if ladder and ladder[-1][0] == round(p):
                ladder[-1][1] = cum
            elif len(ladder) < LADDER_STEPS:
                ladder.append([round(p), cum])
        out[iid] = dict(minp=round(ls[0][0]), mkt=math.floor(spent / want), med=round(unit_at(ls, (qty - 1) // 2)),
                        qty=qty, n=len(ls), ladder=ladder)
    return out


LADDER_STEPS = 60  # cheapest price levels kept per item: enough to count the units listed under value


def units_below(ladder, price):
    """Units listed under `price`, from a [[price, cumulative units], ...] ladder (a lower bound past its end)."""
    n = 0
    for p, cum in ladder:
        if p >= price:
            break
        n = cum
    return n


def listing_map(auctions, commodities):
    """{id: {auction id: [unit price, quantity, about to expire]}}, the input for `sold_units` an hour later."""
    out = {}
    for a in auctions:
        if a["item"].get("bonus_lists") or not a.get("buyout"):
            continue
        out.setdefault(a["item"]["id"], {})[str(a["id"])] = [round(a["buyout"] / a["quantity"]), a["quantity"],
                                                             a.get("time_left") == "SHORT"]
    for a in commodities:
        out.setdefault(a["item"]["id"], {})[str(a["id"])] = [a["unit_price"], a["quantity"], a.get("time_left") == "SHORT"]
    return out


def sold_units(prev, cur, band):
    """Units that left the house between two consecutive hourly scans, per item, counted as sold.

    prev is {id: dict(mkt=market value then, l=listing map)}, cur a `listing_map`. A listing that is gone, or a
    commodity whose quantity dropped, counts as sold, unless it was about to expire (time left SHORT) or was
    priced over `band` x the market value then: those are mostly undercut sellers cancelling to repost.
    """
    out = {}
    for iid, old in prev.items():
        new = cur.get(iid, {})
        cap = band * old["mkt"] if old["mkt"] else float("inf")
        n = 0
        for aid, (p, q, short) in old["l"].items():
            if p > cap:
                continue
            left = new.get(aid)
            if left is None:
                n += 0 if short else q
            elif left[1] < q:
                n += q - left[1]
        out[iid] = n
    return out


def unit_at(ls, k):
    """Price of the k-th cheapest unit (0-based) in sorted (price, quantity) listings."""
    for p, q in ls:
        if k < q:
            return p
        k -= q
    raise IndexError(k)


def apply_live(rows, live):
    """Item rows with their listing prices replaced by newer ones. Items missing from `live` have none listed."""
    none = dict(minp=0, mkt=0, med=0, qty=0, n=0, ladder=[])
    return {iid: dict(it, **live.get(iid, none)) for iid, it in rows.items()}


def apply_sales(rows, sales):
    """Item rows with TSM's region figures ({id: [sold_per_day, sale_rate, avg_sale]}) swapped in where TSM has the item."""
    out = {}
    for iid, it in rows.items():
        s = sales.get(iid)
        out[iid] = dict(it, spd=s[0], sr=s[1], avg_sale=s[2]) if s else it
    return out


def value_of(series, upto, avg_sale, R):
    """Expected resale value, from daily history before day index `upto`.

    Median daily market value over 7 days, pulled down to follow a falling price,
    capped at 1.2x the 14-day median (no paying for hype) and 1.35x the region's
    average sale price. Returns (value, 7-day median, 14-day median).
    """
    mk3 = med([d[1] for d in series[max(0, upto - 3):upto] if d])
    mk7 = med([d[1] for d in series[max(0, upto - 7):upto] if d])
    last14 = [d[1] for d in series[max(0, upto - 14):upto] if d and d[1]]
    mk14 = med(last14)
    if not mk7 or len(last14) < R["min_days"]:
        return 0, mk7, mk14
    v = min(mk7, 1.05 * mk3) if mk3 else mk7
    if mk14:
        v = min(v, 1.2 * mk14)
    if avg_sale:
        v = min(v, 1.35 * avg_sale)
    return v, mk7, mk14


def falling(it, series, today, hourly, now, R):
    """Is the price still dropping?

    With 24h of hourly snapshots: yes if the cheap end made a new low in the last
    `new_low_hours` (the "wait for 12 hours with no new low" rule). Before that,
    fall back to daily data: down 15% in 24h, or under 85% of the last 3 days.
    """
    if hourly:
        w = R["new_low_hours"] * HOUR
        recent = [m for t, m in hourly if now - w < t <= now and m]
        before = [m for t, m in hourly if now - 2 * w < t <= now - w and m]
        if recent and before:
            return min(recent) < R["new_low_margin"] * min(before), "hourly"
    prev = med([d[1] for d in series[max(0, today - 3):today] if d])
    daily = (it["chg24"] is not None and it["chg24"] <= R["fall_24h"]) or bool(prev and it["mkt"] < R["fall_3d"] * prev)
    return daily, "daily"


def normal_listed(series, upto):
    """Median units listed per day over the 7 days before day index `upto` (0 if unknown)."""
    return med([d[3] for d in series[max(0, upto - 7):upto] if d and len(d) > 3])


def glutted(qty, normal, R):
    """Listings over `glut` x their normal: sellers are still dumping, so the price can fall further."""
    return bool(normal) and qty > (1 + R["glut"]) * normal


def speed(it, house, R):
    """(sold per day, source): our own house's count once it has `house_min_hours` of scans, else TSM's region figure."""
    h = house.get(it["id"]) if house else None
    if h and h[1] >= R["house_min_hours"]:
        return h[0], "house"
    return it["spd"], "region"


def days_to_sell(it, sell_at, qs, spd):
    """Days to sell `qs` units at `sell_at`: they queue behind every unit already listed cheaper, minus the qs bought.

    None without Blizzard's listings (no ladder) or without sales.
    """
    if not it.get("ladder") or spd <= 0:
        return None
    ahead = max(0, units_below(it["ladder"], sell_at) - qs)
    return (ahead + qs) / spd


def classify(rows, hist, hourly_of, now, R, house=None):
    """Current calls: snipes, buys, waiting and sells.

    `house` is {id: (sold per day, hours counted)} from our own scans. Snipes, buys and waits must resell within
    `max_sell_days` and are ranked by expected gold per day: profit after the cut x units / days to sell.
    """
    cut = R["cut"]
    tabs = {"snipes": [], "buys": [], "waiting": [], "sells": []}
    for iid, it in rows.items():
        s = hist.get(iid)
        if not s or not it["minp"]:
            continue
        today = len(s) - 1
        v, mk7, mk14 = value_of(s, today, it["avg_sale"], R)
        if not v:
            continue
        spd, src = speed(it, house, R)
        liquid = spd >= R["min_spd"] and it["sr"] >= R["min_sr"]
        qs = max(1, round(min(spd * 1.5, max(1, it["qty"] * 0.15))))
        c = dict(id=iid, name=it["name"], q=it["q"], minp=it["minp"], mkt=it["mkt"], med=it["med"], qty=it["qty"],
                 spd=round(spd, 1), spd_src=src, region_spd=round(it["spd"], 1), sr=round(it["sr"], 2),
                 chg24=it["chg24"], v=round(v), mk14=round(mk14), qs=qs)

        def flip(price):
            """Profit per unit, days to sell, gold per day, or None if it can't resell in time."""
            unit = cut * v - price
            days = days_to_sell(it, v, qs, spd)
            if days is not None and days > R["max_sell_days"]:
                return None
            hold = days if days is not None else qs / spd if spd else R["max_sell_days"]
            return unit, days, unit * qs / max(1.0, hold)

        # Snipe: a stray cheap listing, far under value and under the rest of the cheap end.
        unit = cut * v - it["minp"]
        if (it["minp"] <= R["snipe_disc"] * v and it["minp"] <= R["snipe_gap"] * it["mkt"] and spd >= 1
                and unit >= R["min_unit"] and unit * qs >= R["min_call"] and unit / it["minp"] >= R["min_roi"]):
            f = flip(it["minp"])
            if f:
                c.update(kind="snipe", buy=round(min(R["snipe_disc"] * v, R["snipe_gap"] * it["mkt"])), unit=round(unit),
                         roi=round(unit / it["minp"], 3), days=f[1] and round(f[1], 1), gpd=round(f[2]), score=f[2])
                tabs["snipes"].append(c)
            continue
        # Buy: the whole cheap end is under value, it sells, it can resell in time, it has gone `new_low_hours`
        # without a new low, and listings are back near normal. Otherwise it waits.
        bunit = cut * v - it["mkt"]
        if (liquid and it["mkt"] and it["mkt"] <= R["buy_mkt"] * v and bunit >= R["min_unit"]
                and bunit * qs >= R["min_call"] and bunit / it["mkt"] >= R["min_roi"]):
            f = flip(it["mkt"])
            if f:
                hourly = hourly_of(iid)
                fall, how = falling(it, s, today, hourly, now, R)
                normal = normal_listed(s, today)
                glut = glutted(it["qty"], normal, R)
                recent = [m for t, m in hourly if now - R["new_low_hours"] * HOUR < t <= now and m]
                c.update(kind="wait" if fall or glut else "buy", buy=round(R["buy_mkt"] * v), unit=round(bunit),
                         roi=round(bunit / it["mkt"], 3), days=f[1] and round(f[1], 1), gpd=round(f[2]), score=f[2],
                         fall=bool(fall), fall_by=how, glut=glut, floor=round(min(recent) if recent else it["mkt"]),
                         typ=[round(mk7), it["mkt"]], listed=[round(normal), it["qty"]])
                tabs["waiting" if fall or glut else "buys"].append(c)
            continue
        # Sell: the cheap end is well over its 14-day value, still rising, on real volume.
        if (liquid and mk14 and it["qty"] >= 5 and it["n"] >= 3 and (it["chg24"] or 0) > 0
                and spd >= R["spike_min_spd"] and R["spike"] * mk14 <= it["mkt"] <= R["spike_max"] * mk14
                and (not it["avg_sale"] or it["mkt"] <= R["spike_vs_sale"] * it["avg_sale"])):
            c.update(kind="sell", over=round(it["mkt"] / mk14, 2), score=(it["mkt"] - mk14) * min(spd, 25))
            tabs["sells"].append(c)
    for k in tabs:
        tabs[k].sort(key=lambda c: -c["score"])
        tabs[k] = tabs[k][:60]
    return tabs


def raid_calls(rows, hist, by_name, cfg, now, R):
    raid_day = cfg["raid_ts"]
    phase = "buy" if now < raid_day - 2 * DAY else "list" if now < raid_day else "sell"
    out = []
    for name, use in cfg["raid"]["items"]:
        iid = by_name.get(name.lower())
        it = rows.get(iid) if iid else None
        if not it:
            out.append(dict(name=name, use=use, missing=True))
            continue
        s = hist.get(iid) or []
        _, _, mk14 = value_of(s, len(s) - 1, it["avg_sale"], R)
        vals = [d[1] for d in s if d and d[1]]
        r = it["minp"] / mk14 if mk14 and it["minp"] else 0
        if not it["minp"]:
            call = ("hold", "None listed right now.")
        elif not r:
            call = ("hold", "Not enough history yet.")
        elif phase == "buy":
            call = ("buy", "Near its 14-day price. Buy now, sell Dec 9 to 12.") if r <= 1.05 else \
                   ("hold", f"{round((r - 1) * 100)}% over its 14-day price. Buy only on dips.") if r <= 1.25 else \
                   ("sell", f"Already {round((r - 1) * 100)}% over its 14-day price. Don't chase it; sell what you hold.")
        elif phase == "list":
            call = ("hold", "Stop buying. List what you hold.")
        else:
            call = ("sell", "Raid demand is here. Sell.") if r >= 1.2 else ("hold", "Demand hasn't hit yet. Hold a few days.")
        out.append(dict(id=iid, name=it["name"], q=it["q"], use=use, minp=it["minp"], mkt=it["mkt"], mk14=round(mk14),
                        lo=min(vals) if vals else 0, hi=max(vals) if vals else 0, spd=round(it["spd"], 1),
                        chg24=it["chg24"], call=call[0], text=call[1]))
    return phase, out


def cap_calls(rows, hist, by_name, cfg, R):
    capmap = {int(k): v for k, v in cfg["caps"]["by_id"].items()}
    for n, cap in cfg["caps"]["by_name"].items():
        iid = by_name.get(n.lower())
        if iid:
            capmap[iid] = cap
    out = []
    for iid, cap in capmap.items():
        it = rows.get(iid)
        if not it:
            continue
        C = cap * 10000
        s = hist.get(iid) or []
        v, _, _ = value_of(s, len(s) - 1, it["avg_sale"], R)
        under = round(min(0.6 * C, 0.75 * (v or C)))
        if not it["minp"]:
            call = ("hold", "None listed right now.")
        elif it["minp"] >= 0.8 * C:
            call = ("sell", "Near the cap. Post just under it.")
        elif v >= 0.5 * C and it["minp"] <= under:
            call = ("buy", "Cheap for an item that trades near its cap. Buy, then sell just under the cap.")
        elif v < 0.5 * C:
            call = ("hold", "Trades far under the cap, so the cap does not matter yet.")
        else:
            call = ("hold", "No edge right now.")
        out.append(dict(id=iid, name=it["name"], q=it["q"], cap=cap, minp=it["minp"], mkt=it["mkt"], v=round(v),
                        under=under, spd=round(it["spd"], 1), call=call[0], text=call[1]))
    return out


def backtest(rows, hist, days, R, span=None):
    """The buy rule replayed on daily history, using only what was known each day.

    Entry: that day's market value (the cheap end, so it could really be bought).
    Exit: market value `hold_days` later, after the cut. Baseline: every liquid item-day.
    `span` = (first, last) day index of entries to replay; default all.
    """
    cut, hz, nd = R["cut"], R["hold_days"], len(days)
    lo, hi = span or (7, nd - 1)
    bt, base = [], []
    for iid, it in rows.items():
        s = hist.get(iid)
        if not s or it["spd"] < R["min_spd"] or it["sr"] < R["min_sr"]:
            continue
        for D in range(max(7, lo), min(hi, nd - 1)):
            d = s[D]
            if not d or not d[1]:
                continue
            fut = s[D + hz] if D + hz < nd - 1 else None
            if fut and fut[1]:
                base.append(cut * fut[1] / d[1] - 1)
            v, _, _ = value_of(s, D, it["avg_sale"], R)
            if not v:
                continue
            mkt = d[1]
            unit = cut * v - mkt
            qs = max(1, round(min(it["spd"] * 1.5, max(1, d[3] * 0.15))))
            if not (mkt <= R["buy_mkt"] * v and unit >= R["min_unit"] and unit * qs >= R["min_call"]
                    and unit / mkt >= R["min_roi"]):
                continue
            prev = med([x[1] for x in s[max(0, D - 3):D] if x])
            if prev and mkt < R["fall_3d"] * prev:
                continue
            if len(d) > 3 and glutted(d[3], normal_listed(s, D), R):
                continue
            ret = round(cut * fut[1] / mkt - 1, 3) if fut and fut[1] else None
            bt.append(dict(id=iid, name=it["name"], q=it["q"], day=days[D], buy=mkt, exit=fut[1] if fut else None,
                           ret=ret, res="open" if ret is None else "win" if ret > 0 else "loss"))
    return summarize(bt, hz, base, key=lambda r: (-r["day"], -(r["ret"] or 0)), limit=R["record_rows"])


def tune(rows, hist, days, R, grid, split=0.6, min_trades=8):
    """Try every combination of the `grid` thresholds and check each on data it was not tuned on.

    Training data is half the items (even ids) on the first `split` of the days; its trades must exit before the
    later days start, so no later price leaks in. Two held-out checks: the other half of the items on the same
    early days ("items"), and every item on the later days ("days"). Combinations are ranked by training average
    return (at least `min_trades` closed trades). Trust a change only when both held-out columns agree.
    Nothing is changed: config.json stays the user's call.
    """
    import itertools
    nd, hz = len(days), R["hold_days"]
    cut_day = max(8 + hz, int(nd * split))
    early, late = (7, cut_day - hz), (cut_day, nd - 1)
    half_a = {i: it for i, it in rows.items() if i % 2 == 0}
    half_b = {i: it for i, it in rows.items() if i % 2 == 1}
    brief = lambda b: dict(trades=b["closed"], rate=b["rate"], avg=b["avg"], medret=b["medret"])

    def check(R2):
        return dict(params={k: R2[k] for k in grid},
                    train=brief(backtest(half_a, hist, days, R2, span=early)),
                    items=brief(backtest(half_b, hist, days, R2, span=early)),
                    days=brief(backtest(rows, hist, days, R2, span=late)))

    out = [check(dict(R, **dict(zip(grid, combo)))) for combo in itertools.product(*grid.values())]
    ok = [r for r in out if r["train"]["trades"] >= min_trades and r["train"]["avg"] is not None]
    ok.sort(key=lambda r: -r["train"]["avg"])
    return dict(days=nd, split_day=days[cut_day] if cut_day < nd else None, train_days=cut_day - hz - 7,
                test_days=nd - 1 - cut_day, combos=len(out), ranked=ok, current=check(R))


def summarize(rows, hz, base=None, key=None, limit=80):
    closed = [r for r in rows if r["ret"] is not None]
    wins = sum(1 for r in closed if r["ret"] > 0)
    if key:
        rows = sorted(rows, key=key)
    out = dict(calls=len(rows), closed=len(closed), wins=wins, hold_days=hz,
               rate=round(wins / len(closed), 3) if closed else None,
               avg=round(stx.mean(r["ret"] for r in closed), 3) if closed else None,
               medret=round(stx.median(r["ret"] for r in closed), 3) if closed else None, rows=rows[:limit])
    if base is not None:
        out.update(base_med=round(stx.median(base), 3) if base else None,
                   base_rate=round(sum(1 for x in base if x > 0) / len(base), 3) if base else None)
    return out


def weekly_result(series, days, week, R, W):
    """(weekend average, midweek average, return) for the trade starting on day `week`, from complete days only.

    The last day of history is still changing, so it is left out. The averages are None until known.
    """
    buy_wd = [WEEKDAYS.index(d) for d in W["buy_days"]]
    sell_wd = [WEEKDAYS.index(d) for d in W["sell_days"]]
    upto = len(days) - 1
    k = int((week - days[0]) // DAY) if days else -1
    if k < 0 or k + len(buy_wd) > upto:
        return None, None, None
    b = [series[j][1] for j in range(k, k + len(buy_wd)) if j < len(series) and series[j] and series[j][1]]
    if len(b) < len(buy_wd):
        return None, None, None
    buy = sum(b) / len(b)
    t = weekly_trades(series, days, buy_wd, sell_wd, R["cut"], k, upto)
    if not t or t[0][0] != days[k]:
        return round(buy), None, None
    sell = sum(series[j][1] for j in t[0][3]) / len(sell_wd)
    return round(buy), round(sell), round(t[0][1], 3)


def weekly_backtest(rows, hist, days, R, W):
    """The weekly picks rebuilt for each past weekend, using only the daily history before it.

    Sales figures and the price floor are today's, since history does not keep them, and the skip list is
    not applied. Results come from the same averages the weekly test uses.
    """
    first = WEEKDAYS.index(W["buy_days"][0])
    out = []
    for k, day in enumerate(days):
        if weekday(day) != first or k + len(W["buy_days"]) > len(days) - 1:
            continue
        past = {i: s[:k] for i, s in hist.items()}
        for p in weekly_cycles(rows, past, days[:k], day, R, W)["picks"]:
            buy, sell, ret = weekly_result(hist[p["id"]], days, day, R, W)
            if buy is None:
                continue
            out.append(dict(id=p["id"], name=p["name"], q=p["q"], day=day, buy=buy, exit=sell, ret=ret,
                            res="open" if ret is None else "win" if ret > 0 else "loss"))
    return summarize(out, 0, key=lambda r: (-r["day"], -(r["ret"] or 0)), limit=R["record_rows"])


# Weekly cycle -----------------------------------------------------------------------------------
# Daily history is in UTC days. A UTC day runs 7 pm to 7 pm US Eastern (8 pm in summer), so the
# default Sat+Sun buy window is Friday evening to Sunday evening Eastern, and Wed+Thu sell is
# Tuesday evening (raid reset) to Thursday evening.

WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def weekday(ts):
    """UTC weekday of a unix time, Monday = 0. 1970-01-01 was a Thursday."""
    return (int(ts) // DAY + 3) % 7


def weekly_trades(series, days, buy_wd, sell_wd, cut, start, upto):
    """One trade per week: buy at the average market value on the buy days, sell at the average
    market value on the next run of sell days, after the cut. Only complete days before `upto`."""
    out = []
    nb, ns = len(buy_wd), len(sell_wd)
    for k in range(start, upto):
        if weekday(days[k]) != buy_wd[0] or k + nb > upto:
            continue
        b = [series[k + j][1] for j in range(nb) if k + j < len(series) and series[k + j] and series[k + j][1]]
        s_idx = [j for j in range(k + nb, min(upto, k + nb + 7)) if weekday(days[j]) in sell_wd][:ns]
        s = [series[j][1] for j in s_idx if j < len(series) and series[j] and series[j][1]]
        if len(b) == nb and len(s_idx) == ns and len(s) == ns:
            out.append((days[k], cut * (sum(s) / ns) / (sum(b) / nb) - 1, list(range(k, k + nb)), s_idx))
    return out


def window(now, wds):
    """(start, end) of the current window of weekdays `wds` if open now, else of the next one."""
    day0 = int(now) // DAY * DAY
    wd = weekday(now)
    if wd in wds:
        start = day0 - wds.index(wd) * DAY
    else:
        start = next(day0 + k * DAY for k in range(1, 8) if weekday(day0 + k * DAY) == wds[0])
    return start, start + len(wds) * DAY


def weekly_cycles(rows, hist, days, now, R, W, avoid_names=()):
    """Items that reliably get cheap in the buy window and dear in the sell window.

    Tested the same way for every item, with no searching for each item's best days (that finds
    as many patterns on fake 6- and 8-day cycles as on the real week). The reverse trade, buying
    in the sell window and selling in the next buy window, is counted as a control: the gap between
    the two counts is how much of the pattern is real.
    """
    cut = R["cut"]
    buy_wd = [WEEKDAYS.index(d) for d in W["buy_days"]]
    sell_wd = [WEEKDAYS.index(d) for d in W["sell_days"]]
    upto = len(days) - 1 if days and int(now) < days[-1] + DAY else len(days)   # skip today's partial day
    start = max(0, upto - W["weeks"] * 7 - 7)
    avoid = {n.lower() for n in avoid_names}

    def ok(rets):
        return (len(rets) >= W["min_trades"] and sum(1 for x in rets if x > 0) / len(rets) >= W["min_win"]
                and stx.median(rets) >= W["min_med"] and min(rets[-2:]) >= W["min_last"])

    picks, paused, fwd, rev, tested = [], [], 0, 0, 0
    for iid, it in rows.items():
        s = hist.get(iid)
        if not s or it["spd"] < W["min_spd"] or it["sr"] < W["min_sr"] or it["mkt"] < W["min_mkt"]:
            continue
        t = weekly_trades(s, days, buy_wd, sell_wd, cut, start, upto)
        rets = [x for _, x, _, _ in t]
        if len(rets) < W["min_trades"]:
            continue
        tested += 1
        back = [x for _, x, _, _ in weekly_trades(s, days, sell_wd, buy_wd, cut, start, upto)]
        rev += ok(back) if len(back) >= W["min_trades"] else 0
        if not ok(rets):
            continue
        fwd += 1
        last_buy = [s[j][1] for _, _, bi, _ in t[-2:] for j in bi]     # the last two weekends
        last_sell = [s[j][1] for _, _, _, si in t[-2:] for j in si]    # and the midweeks after them
        units = max(1, round(min(it["spd"] * 1.5, it["qty"] * 0.15)))
        p = dict(id=iid, name=it["name"], q=it["q"], mkt=it["mkt"], minp=it["minp"], spd=round(it["spd"], 1),
                 buy_under=round(med(last_buy)), sell_at=round(med(last_sell)), n=len(rets),
                 won=sum(1 for x in rets if x > 0), med=round(stx.median(rets), 3), rets=[round(x, 3) for x in rets],
                 weeks=[d for d, _, _, _ in t], units=units)
        p["gold"] = round(p["med"] * (p["buy_under"] or it["mkt"]) * units)   # profit a week at the buy price
        p["under"] = bool(it["mkt"] and p["buy_under"] and it["mkt"] <= p["buy_under"])
        (paused if it["name"].lower() in avoid else picks).append(p)
    picks.sort(key=lambda p: -p["gold"])
    paused.sort(key=lambda p: -p["gold"])
    wd = weekday(now)
    phase = "buy" if wd in buy_wd else "sell" if wd in sell_wd else "hold"
    return dict(phase=phase, buy_days=W["buy_days"], sell_days=W["sell_days"], buy_window=window(now, buy_wd),
                sell_window=window(now, sell_wd), picks=picks[:W["show"]], paused=paused[:W["show"]],
                signal=dict(tested=tested, forward=fwd, reverse=rev), weeks=W["weeks"],
                rules={k: W[k] for k in ("min_trades", "min_win", "min_med", "min_last", "min_spd")})
