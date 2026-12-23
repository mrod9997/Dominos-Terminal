"""Run with: python -m unittest discover tests

Fixture: 15 real items from the US PvP Horde house scan of 2026-12-04 (Umbral Market).
"""
import copy
import json
import os
import tempfile
import time
import unittest
from unittest import mock

from undercut import __main__ as cli, engine, state
from undercut.__main__ import load_cfg, run
from undercut.engine import DAY, HOUR

HERE = os.path.dirname(__file__)
ROOT = os.path.dirname(HERE)
CFG = load_cfg(os.path.join(ROOT, "config.json"))
R = CFG["rules"]
ITEMS = json.load(open(os.path.join(HERE, "fixtures", "items.json")))
HIST = json.load(open(os.path.join(HERE, "fixtures", "history.json")))
COOKBOOK = 18358


def scan_at(t, tweak=None):
    """A copy of the fixture scan published at time t, optionally changing one item."""
    items = copy.deepcopy(ITEMS)
    items["ts"] = items["scanned"] = t
    if tweak:
        F = {f: i for i, f in enumerate(items["fields"])}
        for r in items["rows"]:
            if r[F["id"]] == tweak[0]:
                for k, v in tweak[1].items():
                    r[F[k]] = v
    return items


class Engine(unittest.TestCase):
    def test_snipe_found(self):
        rows = engine.parse_items(ITEMS)
        hist = {int(k): v for k, v in HIST["items"].items()}
        tabs = engine.classify(rows, hist, lambda i: [], ITEMS["ts"], R)
        self.assertIn(COOKBOOK, [c["id"] for c in tabs["snipes"]])
        for c in tabs["snipes"] + tabs["buys"]:
            self.assertGreater(c["unit"], 0)
            self.assertLess(c["buy"], c["v"])

    def test_value_needs_history(self):
        self.assertEqual(engine.value_of([[1, 100, 100, 1]] * 3, 3, 0, R)[0], 0)

    def test_hourly_new_low_means_falling(self):
        it = dict(chg24=0, mkt=80)
        now = 100 * 3600
        steady = [(now - h * 3600, 100) for h in range(24, 0, -1)] + [(now, 100)]
        dropping = [(now - h * 3600, 100) for h in range(24, 12, -1)] + [(now - h * 3600, 80) for h in range(11, -1, -1)]
        self.assertFalse(engine.falling(it, [], 0, steady, now, R)[0])
        fall, how = engine.falling(it, [], 0, dropping, now, R)
        self.assertTrue(fall)
        self.assertEqual(how, "hourly")


class BlizzardPrices(unittest.TestCase):
    def test_umbral_definitions(self):
        auctions = [
            dict(id=1, item=dict(id=7), buyout=300, quantity=1),
            dict(id=2, item=dict(id=7), buyout=1000, quantity=5),  # 200 each
            dict(id=3, item=dict(id=7), buyout=90, quantity=1, ),
            dict(id=4, item=dict(id=7, bonus_lists=[1]), buyout=10, quantity=1),  # random suffix: skipped
            dict(id=5, item=dict(id=7), bid=5, quantity=1),  # bid only: skipped
        ]
        commodities = [dict(id=6, item=dict(id=9), unit_price=40, quantity=10),
                       dict(id=7, item=dict(id=9), unit_price=10, quantity=10)]
        p = engine.blizzard_prices(auctions, commodities)
        # item 7 units: 90, 200 x5, 300 -> 7 units; 15% = 1.05 -> 1 unit; lower median = 4th unit
        self.assertEqual(p[7], dict(minp=90, mkt=90, med=200, qty=7, n=3, ladder=[[90, 1], [200, 6], [300, 7]]))
        # item 9: 20 units at 10 x10, 40 x10; 15% = 3 units; lower median = 10th unit
        self.assertEqual(p[9], dict(minp=10, mkt=10, med=10, qty=20, n=2, ladder=[[10, 10], [40, 20]]))
        self.assertEqual([engine.units_below(p[7]["ladder"], x) for x in (90, 91, 250, 1000)], [0, 1, 6, 7])
        # 15% of 10 units = 1.5 -> 2 units (half up); average 145.5 -> 145 (rounded down)
        p = engine.blizzard_prices([dict(id=i, item=dict(id=3), buyout=b, quantity=1)
                                    for i, b in enumerate([100, 191] + [500] * 8)], [])
        self.assertEqual(p[3]["mkt"], 145)

    def test_apply_live_marks_unlisted_items(self):
        rows = engine.parse_items(ITEMS)
        new = engine.apply_live(rows, {COOKBOOK: dict(minp=1, mkt=2, med=3, qty=4, n=5)})
        self.assertEqual((new[COOKBOOK]["minp"], new[COOKBOOK]["n"]), (1, 5))
        other = next(i for i in rows if i != COOKBOOK)
        self.assertEqual(new[other]["minp"], 0)
        self.assertEqual(new[other]["name"], rows[other]["name"])


class Algorithm(unittest.TestCase):
    def test_sold_units(self):
        prev = {7: dict(mkt=100, l={"a": [90, 1, False],    # gone: sold
                                    "b": [95, 2, True],     # gone but about to expire: not counted
                                    "c": [500, 1, False],   # gone but far over market: a repost, not counted
                                    "d": [100, 10, False]})}  # commodity stack down to 4: 6 sold
        cur = {7: {"d": [100, 4, False], "e": [80, 3, False]}}
        self.assertEqual(engine.sold_units(prev, cur, 1.2), {7: 7})

    def test_house_speed_from_snapshots(self):
        snaps = state.Snapshots({})
        rows = {7: dict(minp=10, mkt=12, qty=5)}
        snaps.add(0, rows, {7}, 72)  # first scan: nothing to compare yet
        snaps.add(3600, rows, {7}, 72, {7: 2})
        snaps.add(7200, {}, {7}, 72, {7: 4})  # sold out: still counted
        self.assertEqual(snaps.house_speed(), {7: (72.0, 2)})
        self.assertEqual(engine.speed(dict(id=7, spd=1.0), snaps.house_speed(), dict(R, house_min_hours=2)), (72.0, "house"))
        self.assertEqual(engine.speed(dict(id=7, spd=1.0), snaps.house_speed(), R), (1.0, "region"))

    def test_buy_skipped_when_too_much_is_listed_under_value(self):
        rows = engine.parse_items(ITEMS)
        hist = {int(k): v for k, v in HIST["items"].items()}
        tabs = engine.classify(rows, hist, lambda i: [], ITEMS["ts"], R)
        c = tabs["snipes"][0]
        it = rows[c["id"]]
        # a short queue keeps the call and gives days to sell; a long one drops it
        it["ladder"] = [[it["minp"], 1], [c["v"] * 2, 2]]
        kept = engine.classify(rows, hist, lambda i: [], ITEMS["ts"], R)["snipes"]
        self.assertIn(c["id"], [x["id"] for x in kept])
        self.assertIsNotNone([x for x in kept if x["id"] == c["id"]][0]["days"])
        it["ladder"] = [[it["minp"], 1], [round(c["v"] * 0.9), 10 ** 6]]
        dropped = engine.classify(rows, hist, lambda i: [], ITEMS["ts"], R)["snipes"]
        self.assertNotIn(c["id"], [x["id"] for x in dropped])

    def test_calls_ranked_by_gold_per_day(self):
        rows = engine.parse_items(ITEMS)
        hist = {int(k): v for k, v in HIST["items"].items()}
        tabs = engine.classify(rows, hist, lambda i: [], ITEMS["ts"], R)
        for k in ("snipes", "buys", "waiting"):
            g = [c["gpd"] for c in tabs[k]]
            self.assertEqual(g, sorted(g, reverse=True))

    def test_tune_keeps_test_days_unseen(self):
        rows = engine.parse_items(ITEMS)
        hist = {int(k): v for k, v in HIST["items"].items()}
        res = engine.tune(rows, hist, HIST["days"], R, {"buy_mkt": [0.8, 0.9], "min_roi": [0.1, 0.2]}, 0.6, 0)
        self.assertEqual(res["combos"], 4)
        self.assertEqual(set(res["current"]), {"params", "train", "items", "days"})
        avgs = [r["train"]["avg"] for r in res["ranked"]]
        self.assertTrue(None not in avgs)  # combos with no training trades are left out
        self.assertEqual(avgs, sorted(avgs, reverse=True))
        # training uses only even item ids; the "items" check only odd ones
        even = {i: it for i, it in rows.items() if i % 2 == 0}
        bt = engine.backtest(even, hist, HIST["days"], R)
        self.assertTrue(all(r["id"] % 2 == 0 for r in bt["rows"]))
        self.assertEqual(res["current"]["params"], {"buy_mkt": R["buy_mkt"], "min_roi": R["min_roi"]})
        nd, hz = len(HIST["days"]), R["hold_days"]
        cut_day = max(8 + hz, int(nd * 0.6))
        train = engine.backtest(rows, hist, HIST["days"], R, span=(7, cut_day - hz))
        self.assertTrue(all(r["day"] < HIST["days"][cut_day - hz] for r in train["rows"]))


def live_from(items, t, tweak=None):
    """Blizzard prices matching an Umbral scan, as fetch_live would build them."""
    F = {f: i for i, f in enumerate(items["fields"])}
    prices = {r[F["id"]]: {k: r[F[k]] for k in ("minp", "mkt", "med", "qty", "n")} for r in items["rows"] if not r[F["bkey"]]}
    if tweak:
        prices[tweak[0]].update(tweak[1])
    return dict(ts=t, modified=t + 280, prices={str(k): v for k, v in prices.items()})


class Pipeline(unittest.TestCase):
    def test_blizzard_prices_win_when_newer(self):
        with tempfile.TemporaryDirectory() as d:
            st, out = os.path.join(d, "state"), os.path.join(d, "data.json")
            t0 = ITEMS["ts"]
            res = run(CFG, scan_at(t0), HIST, st, out, live_from(ITEMS, t0, (COOKBOOK, {"minp": 999})))
            self.assertEqual(res["prices"], "blizzard")
            self.assertEqual(res["scan"], t0)
            data = json.load(open(out))
            self.assertEqual(data["source"], dict(prices="blizzard", umbral=t0, sales="umbral", tsm=ITEMS["tsm_ts"]))
            cookbook = [c for t in data["tabs"].values() for c in t if c["id"] == COOKBOOK]
            self.assertTrue(cookbook)
            self.assertTrue(all(c["minp"] == 999 for c in cookbook))
            # same Blizzard scan again: no new snapshot
            again = run(CFG, scan_at(t0), HIST, st, out, live_from(ITEMS, t0))
            self.assertFalse(again["new_scan"])
            # an older Blizzard scan loses to Umbral's
            older = run(CFG, scan_at(t0 + 3600), HIST, st, out, live_from(ITEMS, t0))
            self.assertEqual(older["prices"], "umbral")

    def test_consecutive_blizzard_scans_count_sales(self):
        with tempfile.TemporaryDirectory() as d:
            st, out = os.path.join(d, "state"), os.path.join(d, "data.json")
            t0 = ITEMS["ts"]
            gromsblood = 8846
            first = live_from(ITEMS, t0)
            first["listings"] = {str(gromsblood): {"1": [4984, 5, False], "2": [4990, 3, False]}}
            run(CFG, scan_at(t0), HIST, st, out, first)
            saved = json.load(open(os.path.join(st, "listings.json")))
            self.assertEqual(saved["ts"], t0)
            second = live_from(ITEMS, t0 + 3600)
            second["listings"] = {str(gromsblood): {"2": [4990, 1, False]}}  # 5 + 2 units gone
            run(CFG, scan_at(t0), HIST, st, out, second)
            snaps = json.load(open(os.path.join(st, "snapshots.json")))
            col = snaps["items"][str(gromsblood)]
            self.assertEqual(len(col[0]), 3)   # first scan: nothing to compare with
            self.assertEqual(col[1][3], 7)
            # a gap of more than an hour: no count
            third = live_from(ITEMS, t0 + 3 * 3600)
            third["listings"] = {}
            run(CFG, scan_at(t0), HIST, st, out, third)
            col = json.load(open(os.path.join(st, "snapshots.json")))["items"][str(gromsblood)]
            self.assertEqual(len(col[2]), 3)

    def test_stale_umbral_takes_24h_change_from_own_scans(self):
        with tempfile.TemporaryDirectory() as d:
            st, out = os.path.join(d, "state"), os.path.join(d, "data.json")
            t0 = ITEMS["ts"]
            for h in range(0, 25):
                run(CFG, scan_at(t0 + h * 3600), HIST, st, out, live_from(ITEMS, t0 + h * 3600))
            # Umbral stuck at t0+24h; Blizzard 3 hours on, with Gromsblood (8846) market value doubled
            gromsblood = 8846
            mkt = live_from(ITEMS, 0)["prices"][str(gromsblood)]["mkt"]
            live = live_from(ITEMS, t0 + 27 * 3600, (gromsblood, {"mkt": 2 * mkt}))
            res = run(CFG, scan_at(t0 + 24 * 3600), HIST, st, out, live)
            self.assertEqual(res["prices"], "blizzard")
            raid = {r["name"]: r for r in json.load(open(out))["raid"]}
            self.assertEqual(raid["Gromsblood"]["chg24"], 100.0)

    def test_umbral_down_uses_saved_copy_only_with_blizzard(self):
        with tempfile.TemporaryDirectory() as st:
            with mock.patch.object(cli, "fetch_house", return_value=(ITEMS, HIST)):
                cli.fetch_umbral(CFG["house"], st, None)
            next_hour = lambda: os.remove(os.path.join(st, "umbral_asked.json"))
            with mock.patch.object(cli, "fetch_house", side_effect=OSError("down")):
                next_hour()
                items, hist = cli.fetch_umbral(CFG["house"], st, live_from(ITEMS, ITEMS["ts"] + 3600))
                self.assertEqual(items["ts"], ITEMS["ts"])
                next_hour()
                with self.assertRaises(OSError):
                    cli.fetch_umbral(CFG["house"], st, None)
            # saved copy already covers Blizzard's hour: Umbral is not asked again
            with mock.patch.object(cli, "fetch_house", side_effect=AssertionError("asked Umbral")):
                cli.fetch_umbral(CFG["house"], st, live_from(ITEMS, ITEMS["ts"]))
        with tempfile.TemporaryDirectory() as st:
            this_hour = int(time.time()) // 3600 * 3600
            with mock.patch.object(cli, "fetch_house", return_value=(scan_at(this_hour), HIST)):
                cli.fetch_umbral(CFG["house"], st, None)
            # no Blizzard, but this hour's Umbral scan is already saved: not asked again
            with mock.patch.object(cli, "fetch_house", side_effect=AssertionError("asked Umbral")):
                items, _ = cli.fetch_umbral(CFG["house"], st, None)
            self.assertEqual(items["ts"], this_hour)
        with tempfile.TemporaryDirectory() as st:
            # Umbral answered with last hour's scan; a newer Blizzard scan later this hour must not ask again
            with mock.patch.object(cli, "fetch_house", return_value=(ITEMS, HIST)):
                cli.fetch_umbral(CFG["house"], st, live_from(ITEMS, ITEMS["ts"] + 3600))
            with mock.patch.object(cli, "fetch_house", side_effect=AssertionError("asked Umbral twice in an hour")):
                items, _ = cli.fetch_umbral(CFG["house"], st, live_from(ITEMS, ITEMS["ts"] + 3600))
            self.assertEqual(items["ts"], ITEMS["ts"])

    def test_glut_holds_a_buy_in_waiting(self):
        rows = engine.parse_items(ITEMS)
        hist = {int(k): v for k, v in HIST["items"].items()}
        loose = dict(R, glut=99)
        buys = engine.classify(rows, hist, lambda i: [], ITEMS["ts"], loose)
        c = (buys["buys"] or buys["waiting"])[0]
        normal = engine.normal_listed(hist[c["id"]], len(hist[c["id"]]) - 1)
        self.assertGreater(normal, 0)
        rows[c["id"]]["qty"] = round(normal * 3)  # sellers dumping: listings triple
        tabs = engine.classify(rows, hist, lambda i: [], ITEMS["ts"], R)
        w = [x for x in tabs["waiting"] if x["id"] == c["id"]][0]
        self.assertTrue(w["glut"])
        self.assertEqual(w["listed"], [round(normal), round(normal * 3)])
        self.assertNotIn(c["id"], [x["id"] for x in tabs["buys"]])

    def test_tsm_sales_used_when_at_least_as_new(self):
        with tempfile.TemporaryDirectory() as d:
            st, out = os.path.join(d, "state"), os.path.join(d, "data.json")
            sales = dict(modified="x", ts=ITEMS["tsm_ts"], items={str(COOKBOOK): [0.5, 0.01, 1]})
            res = run(CFG, scan_at(ITEMS["ts"]), HIST, st, out, sales=sales)
            self.assertEqual(res["sales"], "tsm")
            # TSM says the cookbook barely sells, so it is no longer called
            tabs = json.load(open(out))["tabs"]
            self.assertNotIn(COOKBOOK, [c["id"] for t in tabs.values() for c in t])
            older = dict(sales, ts=ITEMS["tsm_ts"] - 1)
            self.assertEqual(run(CFG, scan_at(ITEMS["ts"]), HIST, st, out, sales=older)["sales"], "umbral")

    def test_tsm_file_downloaded_only_when_changed(self):
        new = dict(modified="Fri, 04 Dec 2026 08:42:54 GMT", ts=1, items={"7": [1.0, 0.5, 100]})
        with tempfile.TemporaryDirectory() as st:
            with mock.patch.object(cli, "fetch_tsm_region", return_value=new) as f:
                self.assertEqual(cli.fetch_sales("us", st), new)
                f.assert_called_with("us", None)
            with mock.patch.object(cli, "fetch_tsm_region", return_value=None) as f:  # 304: unchanged
                self.assertEqual(cli.fetch_sales("us", st), new)
                f.assert_called_with("us", new["modified"])
            with mock.patch.object(cli, "fetch_tsm_region", side_effect=OSError("down")):
                self.assertEqual(cli.fetch_sales("us", st), new)

    def test_tsm_csv_parsed(self):
        from undercut import fetch
        body = ("itemId,name,marketValue,historical,avgSalePrice,saleRate,soldPerDay,updatedAt\n"
                "8846,Gromsblood,4987,5000,2599,0.702,1303.965,2026-12-03T08:17:32Z\n"
                "7192,,100,90,,0,0,2026-12-03T08:17:32Z\n").encode()
        resp = mock.MagicMock()
        resp.__enter__.return_value = resp
        resp.read.return_value = body
        resp.headers = {"Last-Modified": "Fri, 04 Dec 2026 08:42:54 GMT"}
        with mock.patch.object(fetch.urllib.request, "urlopen", return_value=resp):
            got = fetch.fetch_tsm_region("us")
        self.assertEqual(got["modified"], "Fri, 04 Dec 2026 08:42:54 GMT")
        self.assertEqual(got["ts"], 1796285852)
        self.assertEqual(got["items"], {"8846": [1303.965, 0.702, 2599], "7192": [0.0, 0.0, 0]})

    def test_no_blizzard_keys_means_umbral_prices(self):
        with mock.patch.dict(os.environ, {"BLIZZARD_CLIENT_ID": "", "BLIZZARD_CLIENT_SECRET": ""}):
            self.assertIsNone(cli.fetch_live(CFG["house"]))
        with mock.patch.dict(os.environ, {"BLIZZARD_CLIENT_ID": "x", "BLIZZARD_CLIENT_SECRET": "y"}), \
                mock.patch.object(cli, "fetch_blizzard", side_effect=OSError("down")):
            self.assertIsNone(cli.fetch_live(CFG["house"]))

    def test_hourly_runs_keep_state_and_score_calls(self):
        cfg = dict(CFG, rules=dict(R, glut=99))  # this test is about logging cadence, not the listings check
        with tempfile.TemporaryDirectory() as d:
            st, out = os.path.join(d, "state"), os.path.join(d, "data.json")
            t0 = ITEMS["ts"]
            first = run(cfg, scan_at(t0), HIST, st, out)
            self.assertTrue(first["new_scan"])
            logged = json.load(open(os.path.join(st, "calls.json")))["calls"]
            self.assertEqual(first["new_calls"], len(logged))
            self.assertEqual([c["kind"] for c in logged if c["id"] == COOKBOOK], ["snipe"])
            again = run(cfg, scan_at(t0), HIST, st, out)
            self.assertFalse(again["new_scan"])
            self.assertEqual(again["new_calls"], 0)
            # 3 days of hourly scans; the cookbook's market value climbs after the call
            for h in range(1, 3 * 24 + 2):
                res = run(cfg, scan_at(t0 + h * 3600, (COOKBOOK, {"mkt": 45000, "minp": 44000})), HIST, st, out)
            self.assertEqual(res["hours"], R["keep_hours"])  # older scans pruned
            data = json.load(open(out))
            call = [r for r in data["live_snipes"]["rows"] if r["id"] == COOKBOOK][0]
            self.assertEqual(call["res"], "win")
            self.assertGreater(call["ret"], 0.5)
            # snipes are scored apart from buys
            self.assertTrue(all(r["kind"] == "snipe" for r in data["live_snipes"]["rows"]))
            self.assertFalse(any(r["kind"] == "snipe" for r in data["live"]["rows"]))
            every = json.load(open(os.path.join(st, "calls.json")))["calls"]
            self.assertEqual(data["live"]["calls"] + data["live_snipes"]["calls"], len(every))
            self.assertEqual(data["live_snipes"]["calls"], sum(1 for c in every if c["kind"] == "snipe"))
            # logged once, then again only after the first call closed
            logged = [c for c in json.load(open(os.path.join(st, "calls.json")))["calls"] if c["id"] == COOKBOOK]
            self.assertEqual(len(logged), 2)
            self.assertGreaterEqual(logged[1]["t"] - logged[0]["t"], R["hold_days"] * 86400)



class Scoring(unittest.TestCase):
    R = dict(hold_days=3, cut=0.95, exit_slack_hours=3, record_rows=100)
    days = [k * DAY for k in range(6)]
    hist = {1: [[0, 100 + k, 0, 5] for k in range(6)]}

    def score(self, log, scans, now, days=None):
        snaps = state.Snapshots({"ts": [t for t, _ in scans], "items": {"1": [[m, m, 5] for _, m in scans]}})
        n = len(days or self.days)
        return state.live_record(log, snaps, {1: self.hist[1][:n]}, self.days[:n], {}, now, self.R)["buys"]["rows"][0]

    def call(self):
        return [dict(id=1, name="x", q=1, kind="buy", t=HOUR, price=50, v=200)]

    def test_hourly_scan_near_exit_wins(self):
        row = self.score(self.call(), [(3 * DAY + 2 * HOUR, 999)], 4 * DAY)
        self.assertEqual(row["exit"], 999)

    def test_much_later_scan_is_not_used(self):
        row = self.score(self.call(), [(4 * DAY, 999)], 5 * DAY)
        self.assertEqual(row["exit"], 103)

    def test_unfinished_day_stays_open(self):
        log = self.call()
        row = self.score(log, [], 3 * DAY + 5 * HOUR, days=self.days[:4])
        self.assertEqual((row["res"], row["exit"]), ("open", None))
        self.assertNotIn("exit", log[0])

    def test_result_is_saved_and_does_not_change(self):
        log = self.call()
        self.score(log, [(3 * DAY + HOUR, 999)], 4 * DAY)
        row = self.score(log, [(8 * DAY, 1)], 9 * DAY)
        self.assertEqual((log[0]["exit"], row["exit"]), (999, 999))


class Weekly(unittest.TestCase):
    """A fake 6-week history: item 1 is cheap every Sat/Sun and dear every Wed/Thu, item 2 is flat."""
    MON = 1796342400 - 4 * 86400   # 2026-11-30 00:00 UTC, a Monday

    def setUp(self):
        self.assertEqual(engine.weekday(self.MON), 0)
        self.days = [self.MON - 35 * 86400 + k * 86400 for k in range(43)]   # Mon Oct 26 .. Mon Dec 7 (partial)
        cyc = {5: 60, 6: 60, 2: 100, 3: 100}
        self.hist = {1: [[0, cyc.get(engine.weekday(d), 80) * 100, 0, 50] for d in self.days],
                     2: [[0, 8000, 0, 50] for _ in self.days]}
        self.rows = {i: dict(id=i, name=f"Item {i}", q=1, mkt=8000, minp=8000, qty=100, spd=20, sr=0.5) for i in (1, 2)}
        self.W = dict(CFG["weekly"], weeks=8)

    def test_weekday_and_windows(self):
        self.assertEqual(engine.weekday(0), 3)   # 1970-01-01 was a Thursday
        fri = self.MON + 4 * 86400 + 3600
        self.assertEqual(engine.window(fri, [5, 6]), (self.MON + 5 * 86400, self.MON + 7 * 86400))
        sun = self.MON + 6 * 86400 + 3600
        self.assertEqual(engine.window(sun, [5, 6])[0], self.MON + 5 * 86400)   # open since Saturday

    def test_cycling_item_is_picked_flat_item_is_not(self):
        now = self.days[-1] + 3600   # an hour into the last (partial) day
        out = engine.weekly_cycles(self.rows, self.hist, self.days, now, R, self.W)
        ids = [p["id"] for p in out["picks"]]
        self.assertEqual(ids, [1])
        p = out["picks"][0]
        self.assertAlmostEqual(p["med"], round(0.95 * 100 / 60 - 1, 3))
        self.assertEqual((p["buy_under"], p["sell_at"]), (6000, 10000))
        self.assertEqual(out["signal"]["reverse"], 0)   # selling into the weekend never pays here
        self.assertEqual(out["phase"], "hold")          # Monday

    def test_avoided_items_are_paused_not_picked(self):
        out = engine.weekly_cycles(self.rows, self.hist, self.days, self.days[-1] + 3600, R, self.W, ["item 1"])
        self.assertEqual(out["picks"], [])
        self.assertEqual([p["id"] for p in out["paused"]], [1])

    def test_partial_day_is_not_traded(self):
        # Make the partial last day a crazy price: it must not change anything.
        self.hist[1][-1] = [0, 1, 0, 50]
        out = engine.weekly_cycles(self.rows, self.hist, self.days, self.days[-1] + 3600, R, self.W)
        self.assertEqual(out["picks"][0]["sell_at"], 10000)


class WeeklyRecord(unittest.TestCase):
    R = dict(cut=0.95, keep_call_days=45, record_rows=100)
    W = dict(buy_days=["Sat", "Sun"], sell_days=["Wed", "Thu"])
    sat = 1796428800   # 2026-12-05 00:00 UTC, a Saturday

    def setUp(self):
        self.days = [self.sat + k * DAY for k in range(8)]
        price = [100, 100, 0, 0, 200, 200, 0, 0]     # Sat Sun . . Wed Thu . .
        self.hist = {1: [[0, m or 150, 0, 5] for m in price]}

    def weekly(self, phase="buy"):
        return dict(phase=phase, buy_window=(self.sat, self.sat + 2 * DAY),
                    picks=[dict(id=1, name="x", q=1, buy_under=110, sell_at=190)])

    def test_picks_saved_once_per_buy_window(self):
        log = []
        self.assertEqual(state.log_weekly(log, self.weekly("hold"), self.sat, self.R), 0)
        self.assertEqual(state.log_weekly(log, self.weekly(), self.sat, self.R), 1)
        self.assertEqual(state.log_weekly(log, self.weekly(), self.sat + HOUR, self.R), 0)
        self.assertEqual(len(log), 1)

    def test_open_until_sell_days_are_over(self):
        log = []
        state.log_weekly(log, self.weekly(), self.sat, self.R)
        row = state.weekly_record(log, self.hist, self.days[:6], self.R, self.W)["rows"][0]
        self.assertEqual((row["res"], row["buy"]), ("open", 100))
        self.assertNotIn("ret", log[0])

    def test_scored_once_and_kept(self):
        log = []
        state.log_weekly(log, self.weekly(), self.sat, self.R)
        row = state.weekly_record(log, self.hist, self.days, self.R, self.W)["rows"][0]
        self.assertEqual((row["buy"], row["exit"], row["ret"], row["res"]), (100, 200, 0.9, "win"))
        again = state.weekly_record(log, {}, [], self.R, self.W)["rows"][0]
        self.assertEqual(again["ret"], 0.9)



if __name__ == "__main__":
    unittest.main()
