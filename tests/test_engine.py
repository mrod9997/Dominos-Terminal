"""Run with: python -m unittest discover tests

Fixture: 15 real items from the US PvP Horde house scan of 2026-12-04 (Umbral Market).
"""
import copy
import json
import os
import tempfile
import unittest

from undercut import engine, state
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


class Pipeline(unittest.TestCase):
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
            call = [r for r in data["live"]["rows"] if r["id"] == COOKBOOK and r["kind"] == "snipe"][0]
            self.assertEqual(call["res"], "win")
            self.assertGreater(call["ret"], 0.5)
            # logged once, then again only after the first call closed
            logged = [c for c in json.load(open(os.path.join(st, "calls.json")))["calls"] if c["id"] == COOKBOOK]
            self.assertEqual(len(logged), 2)
            self.assertGreaterEqual(logged[1]["t"] - logged[0]["t"], R["hold_days"] * 86400)


if __name__ == "__main__":
    unittest.main()
