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
        self.assertEqual(p[7], dict(minp=90, mkt=90, med=200, qty=7, n=3))
        # item 9: 20 units at 10 x10, 40 x10; 15% = 3 units; lower median = 10th unit
        self.assertEqual(p[9], dict(minp=10, mkt=10, med=10, qty=20, n=2))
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
            with mock.patch.object(cli, "fetch_house", side_effect=OSError("down")):
                items, hist = cli.fetch_umbral(CFG["house"], st, live_from(ITEMS, ITEMS["ts"] + 3600))
                self.assertEqual(items["ts"], ITEMS["ts"])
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
        with tempfile.TemporaryDirectory() as d:
            st, out = os.path.join(d, "state"), os.path.join(d, "data.json")
            t0 = ITEMS["ts"]
            first = run(CFG, scan_at(t0), HIST, st, out)
            self.assertTrue(first["new_scan"])
            self.assertEqual(first["new_calls"], 1)
            again = run(CFG, scan_at(t0), HIST, st, out)
            self.assertFalse(again["new_scan"])
            self.assertEqual(again["new_calls"], 0)
            # 3 days of hourly scans; the cookbook's market value climbs after the call
            for h in range(1, 3 * 24 + 2):
                res = run(CFG, scan_at(t0 + h * 3600, (COOKBOOK, {"mkt": 45000, "minp": 44000})), HIST, st, out)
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


if __name__ == "__main__":
    unittest.main()
