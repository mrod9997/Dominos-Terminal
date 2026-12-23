"""What the engine remembers between hourly runs.

state/snapshots.json  the last `keep_hours` of hourly scans for liquid items:
                      {"ts": [t, ...], "items": {"id": [[minp, mkt, qty(, sold)] or null, ...]}}
                      sold = units that left the house since the scan an hour before (Blizzard scans only)
state/listings.json   this hour's Blizzard listings for those items, to count what sold by the next scan:
                      {"ts": t, "items": {"id": {"mkt": m, "l": {auction id: [unit price, qty, about to expire]}}}}
state/calls.json      every snipe and buy call the engine has made, for the live track record:
                      {"calls": [{id, name, q, kind, t, price, v, exit (once scored)}, ...]}
state/weekly.json     the weekly picks as first shown in each buy window, for their own track record:
                      {"calls": [{id, name, q, day, under, sell_at, buy, exit, ret (once scored)}, ...]}

The GitHub workflow keeps the state folder on the `data` branch (one commit, force-pushed).
"""
import json
import os

from .engine import DAY, HOUR, summarize, weekly_result


def load_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def save_json(path, obj):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(obj, f, separators=(",", ":"))
    os.replace(tmp, path)


class Snapshots:
    def __init__(self, data):
        self.ts = list(data.get("ts", []))
        self.items = {int(k): v for k, v in data.get("items", {}).items()}

    def has(self, t):
        return t in self.ts

    def add(self, t, rows, keep_ids, keep_hours, sold_by_id=None):
        """Append one scan. Rows for ids in keep_ids (or already tracked) are stored, with units sold if counted."""
        if self.has(t):
            return False
        ids = set(keep_ids) | set(self.items)
        n = len(self.ts)
        self.ts.append(t)
        for iid in ids:
            col = self.items.setdefault(iid, [None] * n)
            it = rows.get(iid) or {}
            sold = (sold_by_id or {}).get(iid)
            if it.get("minp"):
                col.append([it["minp"], it["mkt"], it["qty"]] + ([sold] if sold is not None else []))
            else:
                col.append([0, 0, 0, sold] if sold is not None else None)
        cutoff = t - keep_hours * HOUR
        drop = sum(1 for x in self.ts if x <= cutoff)
        if drop:
            self.ts = self.ts[drop:]
            for iid in list(self.items):
                self.items[iid] = self.items[iid][drop:]
        for iid in [i for i, col in self.items.items() if not any(col)]:
            del self.items[iid]
        return True

    def hourly(self, iid):
        """[(t, market value)] for one item, oldest first."""
        col = self.items.get(iid)
        if not col:
            return []
        return [(t, c[1]) for t, c in zip(self.ts, col) if c]

    def mkt_at(self, iid, t, slack):
        """Market value at the first scan from t to `slack` seconds after it, or None."""
        col = self.items.get(iid)
        if not col:
            return None
        for x, c in zip(self.ts, col):
            if t <= x <= t + slack and c and c[1]:
                return c[1]
        return None

    def house_speed(self):
        """{id: (units sold per day on this house, hours counted)} from the hours that have a sold count."""
        out = {}
        for iid, col in self.items.items():
            sold = [c[3] for c in col if c and len(c) > 3]
            if sold:
                out[iid] = (sum(sold) / len(sold) * 24, len(sold))
        return out

    def mkt_near(self, iid, t, slack):
        """Market value from the scan closest to t, if one is within `slack` seconds."""
        col = self.items.get(iid) or []
        near = [(abs(x - t), c[1]) for x, c in zip(self.ts, col) if c and abs(x - t) <= slack]
        return min(near)[1] if near else None

    def dump(self):
        return {"ts": self.ts, "items": {str(k): v for k, v in self.items.items()}}


def log_calls(log, tabs, now, R):
    """Add this scan's snipes and buys to the call log, once per item per cooldown."""
    window = max(R["call_cooldown_hours"] * HOUR, R["hold_days"] * DAY)  # no repeat while a call is still open
    recent = {c["id"] for c in log if c["t"] > now - window}
    added = 0
    for c in tabs["snipes"] + tabs["buys"]:
        if c["id"] in recent:
            continue
        price = c["minp"] if c["kind"] == "snipe" else c["mkt"]
        log.append(dict(id=c["id"], name=c["name"], q=c["q"], kind=c["kind"], t=now, price=price, v=c["v"]))
        recent.add(c["id"])
        added += 1
    keep = now - R["keep_call_days"] * DAY
    log[:] = [c for c in log if c["t"] >= keep]
    return added


def live_record(log, snaps, hist, days, rows, now, R):
    """Score every logged call: bought at the call price, sold `hold_days` later at market value, after the cut.

    The exit price is an hourly scan within `exit_slack_hours` of the exit time, else that day's history once the
    day is over. It is saved on the call in `log`, so a result never changes after it is first scored. A call with
    neither price stays open.

    Returns dict(buys=..., snipes=...), scored separately: a snipe is one listing seen at the hourly scan that
    someone else may buy first, so its record is a best case and must not inflate the buy rule's.
    """
    hz, cut = R["hold_days"], R["cut"]
    out = []
    for c in log:
        t_exit = c["t"] + hz * DAY
        exit_ = c.get("exit")
        if not exit_ and t_exit <= now:
            exit_ = snaps.mkt_at(c["id"], t_exit, R["exit_slack_hours"] * HOUR)
            if not exit_ and days:
                s = hist.get(c["id"]) or []
                di = int((t_exit - days[0]) // DAY)
                # the last day in history is still changing, so only an earlier one is final
                if 0 <= di < min(len(s), len(days) - 1) and s[di]:
                    exit_ = s[di][1]
            if exit_:
                c["exit"] = exit_
        cur = rows.get(c["id"])
        ret = round(cut * exit_ / c["price"] - 1, 3) if exit_ and c["price"] else None
        now_ret = round(cut * cur["mkt"] / c["price"] - 1, 3) if cur and cur["mkt"] and c["price"] else None
        out.append(dict(c, exit=exit_, ret=ret, now_ret=now_ret,
                        res="open" if ret is None else "win" if ret > 0 else "loss"))
    newest = lambda r: -r["t"]
    return dict(buys=summarize([r for r in out if r["kind"] != "snipe"], hz, key=newest, limit=R["record_rows"]),
                snipes=summarize([r for r in out if r["kind"] == "snipe"], hz, key=newest, limit=R["record_rows"]))


def log_weekly(log, weekly, now, R):
    """Save the weekly picks once per buy window, as first shown. Returns how many were added."""
    day = weekly["buy_window"][0]
    keep = now - R["keep_call_days"] * DAY
    log[:] = [c for c in log if c["day"] >= keep]
    if weekly["phase"] != "buy" or any(c["day"] == day for c in log):
        return 0
    log.extend(dict(id=p["id"], name=p["name"], q=p["q"], day=day, under=p["buy_under"], sell_at=p["sell_at"])
               for p in weekly["picks"])
    return len(weekly["picks"])


def weekly_record(log, hist, days, R, W):
    """Score the saved weekly picks: weekend average against midweek average, after the cut.

    A result is saved on the pick the first time both are known, so it never changes afterwards.
    """
    out = []
    for c in log:
        row = dict(c)
        if "ret" not in c:
            buy, sell, ret = weekly_result(hist.get(c["id"]) or [], days, c["day"], R, W)
            if ret is not None:
                c.update(buy=buy, exit=sell, ret=ret)
            row.update(buy=buy, exit=sell, ret=ret)
        row["res"] = "open" if row["ret"] is None else "win" if row["ret"] > 0 else "loss"
        out.append(row)
    return summarize(out, 0, key=lambda r: (-r["day"], -(r["ret"] or 0)), limit=R["record_rows"])
