"""Tests for shs_risk_ranker.py. All data is synthetic.

Run from the repo root:
    python -m unittest discover -s tools/shs-risk-ranker/tests -v
or:
    python tools/shs-risk-ranker/shs_risk_ranker.py --self-test

synthetic_daily_score.csv (data 2026-03-01..2026-03-14; previous week 03-01..03-07, current week 03-08..03-14):
  1001  13 x 8.0 + 9.0 on the last day -> score 8.14, prev 8.0, Stable, High. A 15.0 day on
        2026-02-20 outside both weeks; one current-week day with an empty explanation
  1002  prev 7 x 5.0, current 7 x 7.0 -> score exactly 7.0 (High boundary), Rising
  1003  prev 7 x 7.0, current 7 x 5.0 -> score exactly 5.0 (Medium boundary), Falling, Medium
  1004  prev mean 6.0 (incl. a 9.0), current 7 x 6.0 -> Stable, Medium
  1005  current week 5 scored days of 10.0 (2 NULL), previous week 3 scored days -> trend Unknown, High
  1006  7 x 4.0 with NULL explanations, previous week 5 scored days (literal NULL and empty) -> Low
  1007  current 7 x 12.0, previous week 2 days -> Unknown, High
  1008  full previous week, 4 scored days in the current week -> insufficient
  1009  prev 3.0, current 4.0 -> Low score, Rising (+1.0) -> Medium risk
  1010  prev 5.0, current 6.5 -> Medium score, Rising (+1.5) -> High risk

../examples/sample_rows.json: the dry-run sample (8 synthetic sites, 2001-2008),
in the shape the agent writes (see README "Expected dry-run output").

Every CLI test passes --out to a temporary folder, so nothing is written to work/.
"""

import ast
import datetime as dt
import fnmatch
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
REPO = ROOT.parent.parent
sys.path.insert(0, str(ROOT))

import shs_risk_ranker as rr  # noqa: E402

CSV = HERE / "synthetic_daily_score.csv"
SAMPLE_JSON = ROOT / "examples" / "sample_rows.json"
SCRIPT = ROOT / "shs_risk_ranker.py"

EXPL = "2.5 HTTP\n1.0 Memory\n0.5 CPU\n---\nTraffic: 1.00x, Automation: 0.90x"
END = dt.date(2026, 6, 14)


def run(**kw):
    return rr.compute(rr.load_rows_csv(CSV), **kw)


def site_rows(site, current, previous=(), end=END):
    """Rows for one site: `previous` covers end-13..end-7 and `current` end-6..end (oldest first, None = NULL)."""
    rows = []
    for offset, scores in ((13, previous), (6, current)):
        for i, s in enumerate(scores):
            rows.append({"site_id": site, "score_date": end - dt.timedelta(days=offset - i),
                         "composite_score": s, "score_explanation": EXPL})
    return rows


def one(current, previous=(), **kw):
    """Classify a single synthetic site and return its result (listed, low or insufficient)."""
    kw.setdefault("end_date", END)
    res = rr.compute(site_rows(1, current, previous), **kw)
    found = res["sites"] + res["low_risk"] + res["insufficient"]
    assert len(found) == 1, res
    return found[0], res


def cli(args, cwd=None):
    return subprocess.run([sys.executable, str(SCRIPT)] + args, capture_output=True, text=True, cwd=cwd)


def write_json(tmp, doc, name="rows.json"):
    p = Path(tmp) / name
    p.write_text(json.dumps(doc), encoding="utf-8")
    return p


def empty_map(tmp):
    """A customer map with no rows, so a local work/site-customers.csv never affects a test."""
    p = Path(tmp) / "empty_map.csv"
    p.write_text("site_id,customer_name\n", encoding="utf-8")
    return p


class ParseExplanationTest(unittest.TestCase):
    def test_full_format(self):
        pts, t, a = rr.parse_explanation(
            "2.5 HTTP\n1.6 Work Poller\n0.0 CPU\n---\nTraffic: 0.85x, Automation: 1.00x")
        self.assertEqual(pts, {"HTTP": 2.5, "Work Poller": 1.6, "CPU": 0.0})
        self.assertEqual((t, a), (0.85, 1.0))

    def test_literal_backslash_n_and_labels_with_spaces(self):
        pts, t, a = rr.parse_explanation(
            "1.2 Exec Serialisation\\n0.4 SAIL/WebAPI\\n---\\nTraffic: 1.00x, Automation: 0.80x")
        self.assertEqual(pts, {"Exec Serialisation": 1.2, "SAIL/WebAPI": 0.4})
        self.assertEqual((t, a), (1.0, 0.8))

    def test_empty_and_null(self):
        for v in (None, "", "NULL", "  "):
            self.assertIsNone(rr.parse_explanation(v))

    def test_missing_multiplier_line(self):
        pts, t, a = rr.parse_explanation("3.0 HTTP\n1.0 Memory")
        self.assertEqual(pts, {"HTTP": 3.0, "Memory": 1.0})
        self.assertIsNone(t)
        self.assertIsNone(a)


class ClassificationRulesTest(unittest.TestCase):
    """The 3 x 3 matrix (score level x trend) plus Unknown, and the >= boundaries."""

    MATRIX = {
        ("High", "Rising"): "High", ("High", "Stable"): "High", ("High", "Falling"): "High",
        ("Medium", "Rising"): "High", ("Medium", "Stable"): "Medium", ("Medium", "Falling"): "Medium",
        ("Low", "Rising"): "Medium", ("Low", "Stable"): "Low", ("Low", "Falling"): "Low",
        ("High", "Unknown"): "High", ("Medium", "Unknown"): "Medium", ("Low", "Unknown"): "Low",
    }

    SCORE = {"High": 8.0, "Medium": 6.0, "Low": 4.5}  # a score at each level; the Low one is above the floor

    def test_risk_level_function(self):
        for (level, trend), want in self.MATRIX.items():
            self.assertEqual(rr.risk_level(level, trend, self.SCORE[level]), want, (level, trend))

    def test_low_rising_floor(self):
        # Low + Rising is Medium only when the score is at least the rising floor (default 4.0, >= semantics).
        self.assertEqual(rr.DEFAULT_RISING_FLOOR, 4.0)
        self.assertEqual(rr.risk_level("Low", "Rising", 4.5), "Medium")
        self.assertEqual(rr.risk_level("Low", "Rising", 4.0), "Medium")
        self.assertEqual(rr.risk_level("Low", "Rising", 3.99), "Low")
        self.assertEqual(rr.risk_level("Low", "Rising", 1.79), "Low")
        for trend in ("Stable", "Falling", "Unknown"):
            self.assertEqual(rr.risk_level("Low", trend, 4.5), "Low", trend)
        # The floor never affects the High and Medium levels.
        self.assertEqual(rr.risk_level("Medium", "Rising", 5.0, rising_floor=5.0), "High")
        self.assertEqual(rr.risk_level("High", "Stable", 7.0, rising_floor=5.0), "High")
        # Through compute: above, exactly at and below the floor.
        s, _ = one([4.5] * 7, [3.5] * 7)
        self.assertEqual((s["score_level"], s["trend"], s["risk_level"]), ("Low", "Rising", "Medium"))
        s, _ = one([4.0] * 7, [3.0] * 7)
        self.assertEqual((s["score"], s["trend"], s["risk_level"]), (4.0, "Rising", "Medium"))
        s, _ = one([3.9, 4.1, 4.0, 4.0, 4.0, 3.95, 4.05], [3.0] * 7)  # mean 4.0 with float noise
        self.assertEqual(s["risk_level"], "Medium")
        s, res = one([3.99] * 7, [3.0] * 7)
        self.assertEqual((s["trend"], res["sites"], res["counts"]["low_risk"]), ("Rising", [], 1))
        s, res = one([1.79] * 7, [1.26] * 7)
        self.assertEqual((s["trend"], res["counts"]["low_risk"], res["counts"]["medium_risk"]), ("Rising", 1, 0))

    def test_custom_rising_floor(self):
        s, res = one([3.5] * 7, [2.5] * 7, rising_floor=3.0)
        self.assertEqual((s["trend"], s["risk_level"]), ("Rising", "Medium"))
        s, res = one([4.5] * 7, [3.5] * 7, rising_floor=4.8)
        self.assertEqual((s["trend"], res["counts"]["low_risk"]), ("Rising", 1))
        s, _ = one([2.0] * 7, [1.0] * 7, rising_floor=0.0)
        self.assertEqual(s["risk_level"], "Medium")
        s, _ = one([4.5] * 7, [3.5] * 7, rising_floor=5.0)  # F = M: Low + Rising is never Medium
        self.assertEqual(s["trend"], "Rising")
        self.assertEqual(rr.compute(site_rows(1, [4.5] * 7, [3.5] * 7), rising_floor=5.0)["counts"]["low_risk"], 1)

    def test_trend_never_lowers_a_level(self):
        order = {"High": 0, "Medium": 1, "Low": 2}
        for (level, trend), got in self.MATRIX.items():
            self.assertLessEqual(order[got], order[level], (level, trend))

    def test_all_cells_end_to_end(self):
        # (current-week score, previous-week score or None for too few days) -> (score level, trend, risk)
        cases = [
            (8.0, 7.0, "High", "Rising", "High"),
            (8.0, 8.0, "High", "Stable", "High"),
            (8.0, 9.0, "High", "Falling", "High"),
            (6.0, 5.0, "Medium", "Rising", "High"),
            (6.0, 6.0, "Medium", "Stable", "Medium"),
            (6.0, 7.0, "Medium", "Falling", "Medium"),
            (4.0, 3.0, "Low", "Rising", "Medium"),
            (3.0, 2.0, "Low", "Rising", "Low"),  # below the rising floor (4.0)
            (4.0, 4.0, "Low", "Stable", "Low"),
            (4.0, 5.0, "Low", "Falling", "Low"),
            (8.0, None, "High", "Unknown", "High"),
            (6.0, None, "Medium", "Unknown", "Medium"),
            (4.0, None, "Low", "Unknown", "Low"),
        ]
        for cur, prev, level, trend, risk in cases:
            with self.subTest(cur=cur, prev=prev):
                previous = [prev] * 7 if prev is not None else [1.0, 1.0, 1.0]  # 3 days -> Unknown
                s, res = one([cur] * 7, previous)
                self.assertEqual(s["trend"], trend)
                if risk == "Low":
                    self.assertEqual(res["sites"], [])
                    self.assertEqual(res["low_risk"], [{"site_id": 1, "slug": "site-1", "name": "unknown (site 1)",
                                                        "score": cur, "trend": trend}])
                else:
                    self.assertEqual((s["score_level"], s["risk_level"]), (level, risk))
                    self.assertEqual(s["prev_score"], prev)
                    self.assertEqual(s["change"], None if prev is None else cur - prev)

    def test_score_level_boundaries(self):
        self.assertEqual(rr.score_level(7.0), "High")
        self.assertEqual(rr.score_level(6.99), "Medium")
        self.assertEqual(rr.score_level(5.0), "Medium")
        self.assertEqual(rr.score_level(4.99), "Low")
        self.assertEqual(rr.score_level(8.0, high=8.0, medium=6.0), "High")
        self.assertEqual(rr.score_level(7.9, high=8.0, medium=6.0), "Medium")
        self.assertEqual(rr.score_level(5.9, high=8.0, medium=6.0), "Low")
        # Exactly at H and M through compute (Stable trend, so the level alone decides).
        self.assertEqual(one([7.0] * 7, [7.0] * 7)[0]["risk_level"], "High")
        self.assertEqual(one([6.9, 7.1, 7.0, 7.0, 7.0, 6.95, 7.05], [7.0] * 7)[0]["score_level"], "High")
        self.assertEqual(one([5.0] * 7, [5.0] * 7)[0]["risk_level"], "Medium")
        self.assertEqual(one([4.99] * 7, [4.99] * 7)[1]["counts"]["low_risk"], 1)

    def test_trend_boundaries(self):
        self.assertEqual(rr.trend_of(0.5), "Rising")
        self.assertEqual(rr.trend_of(0.49), "Stable")
        self.assertEqual(rr.trend_of(-0.5), "Falling")
        self.assertEqual(rr.trend_of(-0.49), "Stable")
        self.assertEqual(rr.trend_of(0.0), "Stable")
        self.assertEqual(rr.trend_of(None), "Unknown")
        self.assertEqual(rr.trend_of(1.0, threshold=1.0), "Rising")
        self.assertEqual(rr.trend_of(0.99, threshold=1.0), "Stable")
        # Exactly +T and -T through compute.
        s, _ = one([5.5] * 7, [5.0] * 7)
        self.assertEqual((s["change"], s["trend"], s["risk_level"]), (0.5, "Rising", "High"))
        s, _ = one([6.0] * 7, [6.5] * 7)
        self.assertEqual((s["change"], s["trend"], s["risk_level"]), (-0.5, "Falling", "Medium"))
        # Float noise: 2.2 - 1.7 is 0.4999999999999998 in floating point; it still counts as +0.5.
        s, _ = one([2.2] * 7, [1.7] * 7, rising_floor=2.0)
        self.assertEqual((s["trend"], s["risk_level"]), ("Rising", "Medium"))
        s, res = one([1.8] * 7, [2.3] * 7)
        self.assertEqual(s["trend"], "Falling")

    def test_custom_thresholds(self):
        s, _ = one([6.5] * 7, [6.0] * 7, high=8.0, medium=6.0, trend_threshold=1.0)
        self.assertEqual((s["score_level"], s["trend"], s["risk_level"]), ("Medium", "Stable", "Medium"))
        s, _ = one([6.5] * 7, [5.5] * 7, high=8.0, medium=6.0, trend_threshold=1.0)
        self.assertEqual((s["trend"], s["risk_level"]), ("Rising", "High"))

    def test_rules_text(self):
        rules = rr.classification_rules()
        self.assertEqual(rules[:3], [
            "Score 7.0 or more: High risk, whatever the trend.",
            "Score from 5.0 to below 7.0: High risk if the trend is Rising, otherwise Medium.",
            "Score below 5.0: Medium risk if the trend is Rising and the score is 4.0 or more, otherwise Low.",
        ])
        self.assertIn("0.5 or more", rules[3])
        self.assertEqual(rr.classification_rules(rising_floor=3.5)[2],
                         "Score below 5.0: Medium risk if the trend is Rising and the score is 3.5 or more, "
                         "otherwise Low.")


class CoverageTest(unittest.TestCase):
    def test_current_week_coverage(self):
        s, res = one([6.0, 6.0, None, None, 6.0, 6.0, None], [6.0] * 7)
        self.assertEqual(res["insufficient"], [{
            "site_id": 1, "slug": "site-1", "name": "unknown (site 1)", "customer_name": None,
            "days_present": 4, "rows_in_window": 7, "prev_days_present": 7, "min_days_required": 5}])
        self.assertEqual(res["counts"]["sites_classified"], 0)
        s, _ = one([6.0, 6.0, None, 6.0, 6.0, 6.0, None], [6.0] * 7)
        self.assertEqual((s["days_present"], s["risk_level"]), (5, "Medium"))
        s, _ = one([6.0] * 4, [6.0] * 7, min_days=4)
        self.assertEqual(s["days_present"], 4)

    def test_previous_week_only_site_is_insufficient(self):
        s, res = one([], [9.0] * 7)
        self.assertEqual((s["days_present"], s["prev_days_present"]), (0, 7))
        self.assertEqual(res["counts"]["sites_insufficient"], 1)
        s, res = one([], [9.0] * 7, min_days=0)
        self.assertEqual(res["counts"]["sites_insufficient"], 1)

    def test_previous_week_unknown(self):
        s, _ = one([6.0] * 7, [9.0, None, 9.0, None, 9.0, None, None])
        self.assertEqual((s["prev_days_present"], s["prev_score"], s["change"], s["trend"]), (3, None, None, "Unknown"))
        self.assertEqual(s["risk_level"], "Medium")
        s, _ = one([6.0] * 7, [9.0, None, 9.0, None, 9.0, 9.0, None])
        self.assertEqual((s["prev_days_present"], s["prev_score"], s["trend"]), (4, 9.0, "Falling"))
        s, _ = one([6.0] * 7, [5.0, 5.0, 5.0], prev_min_days=3)
        self.assertEqual((s["prev_score"], s["trend"], s["risk_level"]), (5.0, "Rising", "High"))


class RankingTest(unittest.TestCase):
    def setUp(self):
        self.res = run()
        self.by_id = {s["site_id"]: s for s in self.res["sites"]}

    def test_window(self):
        r = self.res
        self.assertEqual((r["prev_start"], r["prev_end"], r["start"], r["end"]),
                         (dt.date(2026, 3, 1), dt.date(2026, 3, 7), dt.date(2026, 3, 8), dt.date(2026, 3, 14)))

    def test_order_high_before_medium_then_score(self):
        got = [(s["rank"], s["site_id"], s["risk_level"], s["score"]) for s in self.res["sites"]]
        self.assertEqual(got, [(1, 1007, "High", 12.0), (2, 1005, "High", 10.0), (3, 1001, "High", 8.14),
                               (4, 1002, "High", 7.0), (5, 1010, "High", 6.5), (6, 1004, "Medium", 6.0),
                               (7, 1003, "Medium", 5.0), (8, 1009, "Medium", 4.0)])

    def test_high_risk_with_lower_score_ranks_above_medium(self):
        rows = site_rows(1, [5.5] * 7, [4.5] * 7) + site_rows(2, [6.5] * 7, [6.5] * 7)
        res = rr.compute(rows)
        self.assertEqual([(s["site_id"], s["risk_level"]) for s in res["sites"]], [(1, "High"), (2, "Medium")])

    def test_tie_breaks_max_then_site_id(self):
        rows = (site_rows(3, [6.0] * 7, [6.0] * 7) + site_rows(2, [6.0] * 7, [6.0] * 7)
                + site_rows(4, [5.0, 7.0, 6.0, 6.0, 6.0, 6.0, 6.0], [6.0] * 7))
        res = rr.compute(rows)
        self.assertEqual([s["site_id"] for s in res["sites"]], [4, 2, 3])

    def test_classification_of_synthetic_sites(self):
        b = self.by_id
        self.assertEqual((b[1002]["score_level"], b[1002]["trend"], b[1002]["change"]), ("High", "Rising", 2.0))
        self.assertEqual((b[1003]["score_level"], b[1003]["trend"], b[1003]["change"]), ("Medium", "Falling", -2.0))
        self.assertEqual((b[1004]["trend"], b[1004]["change"], b[1004]["prev_score"]), ("Stable", 0.0, 6.0))
        self.assertEqual((b[1005]["trend"], b[1005]["prev_days_present"]), ("Unknown", 3))
        self.assertEqual((b[1007]["trend"], b[1007]["prev_days_present"]), ("Unknown", 2))
        self.assertEqual((b[1009]["score_level"], b[1009]["trend"], b[1009]["risk_level"]), ("Low", "Rising", "Medium"))
        self.assertEqual((b[1010]["score_level"], b[1010]["trend"], b[1010]["risk_level"]), ("Medium", "Rising", "High"))

    def test_low_risk_and_counts(self):
        self.assertEqual(self.res["low_risk"], [{"site_id": 1006, "slug": "site-1006", "name": "unknown (site 1006)",
                                                 "score": 4.0, "trend": "Stable"}])
        self.assertEqual(self.res["counts"], {"sites_in_window": 10, "sites_classified": 9, "high_risk": 5,
                                              "medium_risk": 3, "low_risk": 1, "sites_listed": 8,
                                              "sites_insufficient": 1})
        self.assertNotIn(1006, self.by_id)

    def test_coverage_exclusion(self):
        self.assertEqual([(s["site_id"], s["days_present"], s["rows_in_window"], s["prev_days_present"])
                          for s in self.res["insufficient"]], [(1008, 4, 4, 7)])
        self.assertNotIn(1008, self.by_id)

    def test_stats_with_out_of_window_row(self):
        s = self.by_id[1001]
        self.assertEqual((s["days_present"], s["prev_days_present"], s["rows_in_window"]), (7, 7, 7))
        self.assertEqual(s["score"], round(57 / 7, 2))
        self.assertEqual(s["prev_score"], 8.0)
        self.assertEqual(s["change"], round(57 / 7 - 8.0, 2))
        self.assertEqual(s["trend"], "Stable")
        self.assertEqual(s["median_score"], 8.0)
        self.assertEqual(s["max_score"], 9.0)  # 15.0 on 2026-02-20 is outside both weeks
        self.assertEqual(s["latest_score"], 9.0)
        self.assertEqual(s["latest_date"], "2026-03-14")
        self.assertEqual(s["days_above"], {"5": 7})

    def test_null_scores(self):
        s = self.by_id[1005]
        self.assertEqual((s["days_present"], s["rows_in_window"]), (5, 7))
        self.assertEqual(s["score"], 10.0)
        self.assertEqual(s["days_above"], {"5": 5})

    def test_null_explanations(self):
        res = run(medium=3.0)  # makes 1006 (4.0, NULL explanations) Medium so it is listed
        s = next(x for x in res["sites"] if x["site_id"] == 1006)
        self.assertEqual((s["days_present"], s["prev_days_present"]), (7, 5))
        self.assertEqual(s["explanation_days"], 0)
        self.assertEqual(s["top_risk_areas"], [])
        self.assertIsNone(s["avg_traffic_multiplier"])

    def test_risk_area_averaging_current_week_only(self):
        s = self.by_id[1001]
        # 6 explained current-week days: 5 x (HTTP 3.0, WP 1.6, Memory 1.0, CPU 0.0) + 1 x (CPU 2.4, HTTP 2.0, WP 1.6).
        self.assertEqual(s["explanation_days"], 6)
        self.assertEqual([(a["label"], a["avg_points"]) for a in s["top_risk_areas"]],
                         [("HTTP", round(17 / 6, 2)), ("Work Poller", 1.6), ("Memory", round(5 / 6, 2))])
        self.assertEqual(s["signal_avg_points"]["CPU"], 0.4)
        self.assertEqual(s["signal_avg_points"]["Integrations"], 0.0)
        self.assertEqual(s["top_risk_areas"][0]["share_pct"], 50.0)
        self.assertEqual(s["avg_total_points"], round(34 / 6, 2))
        self.assertEqual(s["avg_traffic_multiplier"], round(5.8 / 6, 2))
        self.assertEqual(s["avg_automation_multiplier"], round(5 / 6, 2))

    def test_full_explanation_shares(self):
        s = self.by_id[1004]
        self.assertEqual([(a["label"], a["avg_points"], a["share_pct"]) for a in s["top_risk_areas"]],
                         [("Exec Engine", 2.0, 57.1), ("HTTP", 1.0, 28.6), ("CPU", 0.5, 14.3)])

    def test_site_fields(self):
        self.assertEqual(rr.SCHEMA_VERSION, 3)
        self.assertEqual(list(self.by_id[1001]), [
            "rank", "site_id", "slug", "name", "customer_name", "risk_level", "score_level", "score", "prev_score",
            "change", "trend", "max_score", "median_score", "latest_score", "latest_date", "days_present",
            "prev_days_present", "rows_in_window", "days_above", "explanation_days", "top_risk_areas",
            "signal_avg_points", "avg_total_points", "avg_traffic_multiplier", "avg_automation_multiplier"])

    def test_top_cap(self):
        res = run(top_n=3)
        self.assertEqual([s["site_id"] for s in res["sites"]], [1007, 1005, 1001])
        self.assertEqual((res["counts"]["sites_listed"], res["counts"]["high_risk"], res["counts"]["medium_risk"]),
                         (3, 5, 3))
        self.assertEqual(len(run()["sites"]), 8)  # no cap by default

    def test_parameters(self):
        # Earlier end date: current week 03-04..03-10, previous 02-25..03-03 -> 1001 has 3 previous days.
        res = run(end_date=dt.date(2026, 3, 10))
        self.assertEqual((res["prev_start"], res["start"], res["end"]),
                         (dt.date(2026, 2, 25), dt.date(2026, 3, 4), dt.date(2026, 3, 10)))
        s = next(x for x in res["sites"] if x["site_id"] == 1001)
        self.assertEqual((s["days_present"], s["prev_days_present"], s["trend"]), (7, 3, "Unknown"))
        res = run(above=(5.0, 7.0))
        self.assertEqual(next(x for x in res["sites"] if x["site_id"] == 1002)["days_above"], {"5": 7, "7": 0})
        res = run(days=3, min_days=3, prev_min_days=3)
        self.assertEqual((res["prev_start"], res["start"]), (dt.date(2026, 3, 9), dt.date(2026, 3, 12)))

    def test_empty_rows(self):
        res = rr.compute([])
        self.assertEqual((res["sites"], res["counts"]["sites_in_window"]), ([], 0))


class CustomerIdentityTest(unittest.TestCase):
    def test_slugify(self):
        self.assertEqual(rr.slugify("Example Co"), "example-co")
        self.assertEqual(rr.slugify("  ACME, Corp. (EU)  "), "acme-corp-eu")
        self.assertEqual(rr.slugify("a__b--c"), "a-b-c")

    def test_fallback_when_not_in_map(self):
        self.assertEqual(rr.customer_identity(1001, {}), ("site-1001", "unknown (site 1001)"))
        self.assertEqual(rr.customer_identity(1001, {1001: "!!!"}), ("site-1001", "unknown (site 1001)"))
        self.assertEqual(rr.customer_identity(1001, {1001: "Example Co"}), ("example-co", "Example Co"))

    def test_slug_and_name_in_results(self):
        res = run(customer_map={1007: "Example Co", 1008: "Gap Co", 1006: "Low Co"})
        s = res["sites"]
        self.assertEqual((s[0]["slug"], s[0]["name"], s[0]["customer_name"]), ("example-co", "Example Co", "Example Co"))
        self.assertEqual((s[1]["slug"], s[1]["name"], s[1]["customer_name"]),
                         ("site-1005", "unknown (site 1005)", None))
        self.assertEqual((res["insufficient"][0]["slug"], res["insufficient"][0]["name"]), ("gap-co", "Gap Co"))
        self.assertEqual((res["low_risk"][0]["slug"], res["low_risk"][0]["name"]), ("low-co", "Low Co"))


class JsonInputTest(unittest.TestCase):
    def _rows(self, site=1, n=10, **fields):
        names = {"site_id": "site_id", "score_date": "score_date",
                 "composite_score": "composite_score", "score_explanation": "score_explanation"}
        names.update(fields)
        return [{names["site_id"]: site, names["score_date"]: (dt.date(2026, 5, 1) + dt.timedelta(days=i)).isoformat(),
                 names["composite_score"]: 5.0, names["score_explanation"]: EXPL} for i in range(n)]

    def test_list_and_wrapped_forms(self):
        rows = self._rows()
        with tempfile.TemporaryDirectory() as tmp:
            for doc in (rows, {"rows": rows}, {"Data": rows}, {"results": {"records": rows}}, {"value": rows}):
                got = rr.load_rows_json(write_json(tmp, doc))
                self.assertEqual(len(got), 10)
                self.assertEqual(got[0]["site_id"], 1)

    def test_auto_match_camel_case_and_prefixes(self):
        self.assertEqual(
            rr.resolve_fields(["siteId", "scoreDate", "compositeScore", "scoreExplanation", "id"]),
            {"site_id": "siteId", "score_date": "scoreDate",
             "composite_score": "compositeScore", "score_explanation": "scoreExplanation"})
        self.assertEqual(
            rr.resolve_fields(["SHS_SITE_DAILY_SCORE.site_id", "SHS_SITE_DAILY_SCORE.score_date",
                               "SHS_SITE_DAILY_SCORE.composite_score", "SHS_SITE_DAILY_SCORE.score_explanation"])
            ["composite_score"], "SHS_SITE_DAILY_SCORE.composite_score")
        self.assertEqual(rr.resolve_fields(["shsSiteId", "SCORE_DATE", "Composite_Score", "score explanation"]),
                         {"site_id": "shsSiteId", "score_date": "SCORE_DATE",
                          "composite_score": "Composite_Score", "score_explanation": "score explanation"})

    def test_field_map(self):
        fm = rr.parse_field_map("site_id=sid,score_date=day,composite_score=score,score_explanation=why")
        rows = self._rows(site_id="sid", score_date="day", composite_score="score", score_explanation="why")
        with tempfile.TemporaryDirectory() as tmp:
            got = rr.load_rows_json(write_json(tmp, rows), fm)
        self.assertEqual(len(got), 10)
        with self.assertRaises(rr.RankerError):
            rr.parse_field_map("siteid=x")
        with self.assertRaises(rr.RankerError):
            rr.parse_field_map("site_id")

    def test_dates_numbers_and_newlines(self):
        rows = [
            {"site_id": "7", "score_date": "2026-05-01T00:00:00Z", "composite_score": "6.5",
             "score_explanation": "2.0 HTTP\\n---\\nTraffic: 1.00x, Automation: 1.00x"},
            {"site_id": 7.0, "score_date": "2026-05-02T00:00:00.000+05:30", "composite_score": 6,
             "score_explanation": "2.0 HTTP\n---\nTraffic: 1.00x, Automation: 1.00x"},
            {"site_id": "7", "score_date": "2026-05-03 00:00:00", "composite_score": None,
             "score_explanation": None},
            {"site_id": 7, "score_date": "2026-05-04", "composite_score": "", "score_explanation": ""},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            got = rr.load_rows_json(write_json(tmp, rows))
        self.assertEqual([r["site_id"] for r in got], [7, 7, 7, 7])
        self.assertEqual([r["score_date"] for r in got],
                         [dt.date(2026, 5, 1), dt.date(2026, 5, 2), dt.date(2026, 5, 3), dt.date(2026, 5, 4)])
        self.assertEqual([r["composite_score"] for r in got], [6.5, 6.0, None, None])
        self.assertEqual(rr.parse_explanation(got[0]["score_explanation"])[0], {"HTTP": 2.0})
        self.assertEqual(rr.parse_explanation(got[1]["score_explanation"])[0], {"HTTP": 2.0})

    def test_date_only_with_zone_suffix(self):
        for text in ("2026-11-17Z", "2026-11-17+05:30", "2026-11-17-05:00", "2026-11-17+0530"):
            self.assertEqual(rr._to_date(text), dt.date(2026, 11, 17), text)
        for text in ("2026-11-17X", "2026-11-17+5", "2026-11-17Zjunk"):
            with self.assertRaises(ValueError):
                rr._to_date(text)

    def test_sample_rows_expected_output(self):
        res = rr.compute(rr.load_rows_json(SAMPLE_JSON))
        self.assertEqual((res["prev_start"], res["start"], res["end"]),
                         (dt.date(2026, 3, 1), dt.date(2026, 3, 8), dt.date(2026, 3, 14)))
        self.assertEqual([(s["site_id"], s["risk_level"], s["score"], s["prev_score"], s["change"], s["trend"])
                          for s in res["sites"]],
                         [(2005, "High", 7.7, None, None, "Unknown"), (2007, "High", 5.5, 4.0, 1.5, "Rising"),
                          (2001, "Medium", 5.2, 5.17, 0.03, "Stable"), (2002, "Medium", 5.2, 5.17, 0.03, "Stable")])
        self.assertEqual([(a["label"], a["avg_points"]) for a in res["sites"][2]["top_risk_areas"]],
                         [("HTTP", 2.6), ("Memory", 1.6), ("CPU", 0.8)])
        self.assertEqual([(s["site_id"], s["score"]) for s in res["low_risk"]], [(2006, 3.53), (2003, 2.83), (2004, 1.0)])
        self.assertEqual([(s["site_id"], s["days_present"]) for s in res["insufficient"]], [(2008, 3)])


class CliTest(unittest.TestCase):
    def assertUserError(self, p, *needles):
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn("ERROR:", p.stderr)
        self.assertNotIn("Traceback", p.stderr)
        for n in needles:
            self.assertIn(n, p.stderr)

    def test_default_paths_are_repo_work_folder(self):
        self.assertEqual(rr.REPO_ROOT, REPO)
        self.assertEqual(rr.DEFAULT_OUT_DIR, REPO / "work")
        self.assertEqual(rr.DEFAULT_CUSTOMER_MAP, REPO / "work" / "site-customers.csv")
        self.assertEqual((rr.OUT_MD, rr.OUT_JSON), ("top-risk-customers.md", "top-risk-customers.json"))

    def test_python38_syntax(self):
        for f in (SCRIPT, Path(__file__)):
            ast.parse(f.read_text(encoding="utf-8"), filename=str(f), feature_version=(3, 8))

    def test_caveats(self):
        text = " ".join(rr.CAVEATS)
        self.assertIn("GREATEST(1.0", text)
        self.assertIn("fewer than 30 calls", text)
        self.assertIn("provisional placeholders", text)
        self.assertIn("two 7-day averages", text)
        self.assertNotIn("flags", text)

    def test_invalid_settings_exit_2(self):
        base = ["--source", "csv", "--csv", str(CSV)]
        for extra, needle in ((["--medium", "7", "--high", "7"], "--medium (7) must be lower than --high (7)"),
                              (["--medium", "8"], "--medium (8) must be lower than --high (7)"),
                              (["--trend-threshold", "-0.1"], "--trend-threshold must be 0 or more"),
                              (["--rising-floor", "5.5"], "--rising-floor (5.5) cannot be higher than --medium (5)"),
                              (["--rising-floor", "6", "--medium", "5.9"],
                               "--rising-floor (6) cannot be higher than --medium (5.9)"),
                              (["--rising-floor", "-1"], "--rising-floor must be 0 or more"),
                              (["--min-days", "8"], "--min-days cannot be larger than --days"),
                              (["--prev-min-days", "8"], "--prev-min-days cannot be larger than --days"),
                              (["--top", "0"], "--top and --days must be >= 1")):
            with tempfile.TemporaryDirectory() as tmp:
                p = cli(base + extra + ["--out", tmp])
                self.assertEqual(p.returncode, 2, extra)
                self.assertIn(needle, p.stderr)
                self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_csv_end_to_end_with_customer_map_and_top(self):
        with tempfile.TemporaryDirectory() as tmp:
            cmap = Path(tmp) / "map.csv"
            cmap.write_text("site_id,customer_name\n1001,Example Co\n1008,Gap Co\n", encoding="utf-8")
            out = Path(tmp) / "run"
            p = cli(["--source", "csv", "--csv", str(CSV), "--top", "3",
                     "--customer-map", str(cmap), "--out", str(out)])
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertIn("5 High, 3 Medium, 1 Low, 1 insufficient.", p.stdout)
            doc = json.loads((out / rr.OUT_JSON).read_text(encoding="utf-8"))
            self.assertEqual((doc["agent"], doc["schema_version"]), ("shs-risk-ranker", 3))
            self.assertEqual(doc["counts"], {"sites_in_window": 10, "sites_classified": 9, "high_risk": 5,
                                             "medium_risk": 3, "low_risk": 1, "sites_listed": 3,
                                             "sites_insufficient": 1})
            self.assertEqual(doc["parameters"]["top_n"], 3)
            self.assertEqual((doc["sites"][2]["customer_name"], doc["sites"][2]["slug"]), ("Example Co", "example-co"))
            self.assertIsNone(doc["sites"][0]["customer_name"])
            self.assertEqual(doc["insufficient_data"][0]["customer_name"], "Gap Co")
            md = (out / rr.OUT_MD).read_text(encoding="utf-8")
            self.assertIn("| 1 | site-1007 | unknown (site 1007) | 1007 | High | 12.00 | - | - | Unknown | 12 | 7 | "
                          "Exec Engine 2.00, HTTP 1.00, CPU 0.50 |", md)
            self.assertIn("| 3 | example-co | Example Co | 1001 | High | 8.14 | 8.00 | +0.14 | Stable | 9 | 7 | "
                          "HTTP 2.83, Work Poller 1.60, Memory 0.83 |", md)
            self.assertNotIn("| 4 |", md)
            self.assertIn("The list is capped at 3 sites (--top).", md)
            self.assertIn("Low risk: 1 site.", md)
            self.assertIn("sources: [SHS daily score CSV export]", md)
            self.assertIn("- gap-co (Gap Co), site 1008: 4 scored days in the current week, 7 in the previous week",
                          md)

    def test_json_end_to_end_schema_v3(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "run"
            p = cli(["--source", "json", "--json", str(SAMPLE_JSON), "--customer-map", str(empty_map(tmp)),
                     "--out", str(out)])
            self.assertEqual(p.returncode, 0, p.stderr)
            doc = json.loads((out / rr.OUT_JSON).read_text(encoding="utf-8"))
        self.assertEqual(doc["schema_version"], 3)
        self.assertEqual(list(doc), ["agent", "schema_version", "generated_at", "source", "window", "classification",
                                     "parameters", "counts", "sites", "low_risk", "insufficient_data", "caveats"])
        self.assertEqual(doc["source"]["type"], "json")
        self.assertEqual(doc["source"]["path"], "tools/shs-risk-ranker/examples/sample_rows.json")
        self.assertEqual(doc["window"], {"start_date": "2026-03-08", "end_date": "2026-03-14", "days": 7,
                                         "previous_start_date": "2026-03-01", "previous_end_date": "2026-03-07"})
        k = doc["classification"]
        self.assertEqual({x: k[x] for x in ("high", "medium", "trend_threshold", "rising_floor", "days", "min_days",
                                            "prev_min_days")},
                         {"high": 7.0, "medium": 5.0, "trend_threshold": 0.5, "rising_floor": 4.0, "days": 7,
                          "min_days": 5, "prev_min_days": 4})
        self.assertEqual(doc["parameters"]["rising_floor"], 4.0)
        self.assertEqual(k["rules"], rr.classification_rules())
        self.assertIn("provisional placeholders, not team-defined", k["note"])
        self.assertIsNone(doc["parameters"]["top_n"])
        self.assertEqual(doc["counts"], {"sites_in_window": 8, "sites_classified": 7, "high_risk": 2,
                                         "medium_risk": 2, "low_risk": 3, "sites_listed": 4, "sites_insufficient": 1})
        self.assertEqual([(s["rank"], s["site_id"], s["risk_level"]) for s in doc["sites"]],
                         [(1, 2005, "High"), (2, 2007, "High"), (3, 2001, "Medium"), (4, 2002, "Medium")])
        self.assertEqual(doc["low_risk"][0], {"site_id": 2006, "slug": "site-2006", "name": "unknown (site 2006)",
                                              "score": 3.53, "trend": "Stable"})
        self.assertEqual(len(doc["low_risk"]), 3)

    def test_json_end_to_end_sample_markdown_format(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "run"
            p = cli(["--source", "json", "--json", str(SAMPLE_JSON), "--customer-map", str(empty_map(tmp)),
                     "--out", str(out)])
            self.assertEqual(p.returncode, 0, p.stderr)
            md = (out / rr.OUT_MD).read_text(encoding="utf-8")
        lines = md.splitlines()
        self.assertEqual(lines[0], "---")
        self.assertEqual(lines[1:3], ["customer: all", "generated_by: shs-risk-ranker"])
        self.assertRegex(lines[3], r"^generated_at: \d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00$")
        self.assertEqual(lines[4:6], ["sources: [SHS daily score record type via Dev MCP]", "---"])
        self.assertEqual(dt.datetime.fromisoformat(lines[3].split(": ", 1)[1]).utcoffset(), dt.timedelta(0))
        self.assertIn("Current week: 2026-03-08 to 2026-03-14 (7 days). Previous week: 2026-03-01 to 2026-03-07.", md)
        self.assertIn("Listed 4 sites: 2 High risk and 2 Medium risk, of 7 sites with at least 5 scored days", md)
        self.assertIn("Classification settings (provisional): High score >= 7.0, Medium score >= 5.0, "
                      "trend threshold 0.5, rising floor 4.0. Score 7.0 or more: High risk, whatever the trend.", md)
        self.assertIn("Score below 5.0: Medium risk if the trend is Rising and the score is 4.0 or more, "
                      "otherwise Low.", md)
        self.assertIn("| Rank | Slug | Name | Site ID | Risk | Avg last 7 days | Avg previous 7 days | Change | Trend | "
                      "Max | Days scored | Top risk areas (avg points) |", md)
        self.assertIn("| 1 | site-2005 | unknown (site 2005) | 2005 | High | 7.70 | - | - | Unknown | 7.9 | 7 | "
                      "HTTP 3.20, Exec Engine 2.50, Memory 2.00 |", md)
        self.assertIn("| 2 | site-2007 | unknown (site 2007) | 2007 | High | 5.50 | 4.00 | +1.50 | Rising | 5.5 | 7 | "
                      "Work Poller 3.00, Exec Engine 1.00, HTTP 0.50 |", md)
        self.assertIn("| 3 | site-2001 | unknown (site 2001) | 2001 | Medium | 5.20 | 5.17 | +0.03 | Stable | 5.4 | 7 | "
                      "HTTP 2.60, Memory 1.60, CPU 0.80 |", md)
        self.assertIn("Low risk: 3 sites.", md)
        self.assertIn("- site-2008 (unknown (site 2008)), site 2008: 3 scored days in the current week, "
                      "0 in the previous week", md)
        heads = ["## Customers", "## Low risk", "## Insufficient data", "## Caveats", "## How this was computed"]
        pos = [md.index(h) for h in heads]
        self.assertEqual(pos, sorted(pos))

    def test_json_camel_case_cli(self):
        rows = [{"siteId": 3, "scoreDate": "2026-05-%02dT00:00:00Z" % (i + 1), "compositeScore": "6.0",
                 "scoreExplanation": EXPL} for i in range(10)]
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "run"
            p = cli(["--source", "json", "--json", str(write_json(tmp, {"data": rows})), "--out", str(out)])
            self.assertEqual(p.returncode, 0, p.stderr)
            doc = json.loads((out / rr.OUT_JSON).read_text(encoding="utf-8"))
            self.assertEqual(doc["sites"][0]["site_id"], 3)
            self.assertEqual(doc["source"]["fields"]["site_id"], "siteId")

    def test_missing_field(self):
        rows = [{"site_id": 1, "score_date": "2026-05-01", "score": 5.0, "score_explanation": EXPL}]
        with tempfile.TemporaryDirectory() as tmp:
            p = cli(["--source", "json", "--json", str(write_json(tmp, rows)), "--out", tmp])
        self.assertUserError(p, "missing required field", "composite_score: not found",
                             "Field names found: score, score_date, score_explanation, site_id", "--field-map")

    def test_field_map_names_unknown_field(self):
        rows = [{"site_id": 1, "score_date": "2026-05-01", "composite_score": 5.0, "score_explanation": EXPL}]
        with tempfile.TemporaryDirectory() as tmp:
            p = cli(["--source", "json", "--json", str(write_json(tmp, rows)), "--out", tmp,
                     "--field-map", "composite_score=compScore"])
        self.assertUserError(p, "'compScore'", "Field names found")

    def test_empty_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            for doc in ([], {"rows": []}):
                p = cli(["--source", "json", "--json", str(write_json(tmp, doc)), "--out", tmp])
                self.assertUserError(p, "0 rows")
            csvp = Path(tmp) / "empty.csv"
            csvp.write_text("site_id,score_date,composite_score,score_explanation\n", encoding="utf-8")
            self.assertUserError(cli(["--source", "csv", "--csv", str(csvp), "--out", tmp]), "0 rows")

    def test_bad_json_and_bad_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.json"
            bad.write_text('{"rows": [ {"site_id": 1, }', encoding="utf-8")
            self.assertUserError(cli(["--source", "json", "--json", str(bad), "--out", tmp]), "not valid JSON")
            self.assertUserError(cli(["--source", "json", "--json", str(write_json(tmp, {"x": 1})), "--out", tmp]),
                                 "no list of rows", "Top-level keys found: x")
            self.assertUserError(cli(["--source", "json", "--json", str(Path(tmp) / "nope.json"), "--out", tmp]),
                                 "not found")
            rows = [{"site_id": 1, "score_date": "05/01/2026", "composite_score": 5, "score_explanation": EXPL}]
            self.assertUserError(cli(["--source", "json", "--json", str(write_json(tmp, rows)), "--out", tmp]),
                                 "row 1", "05/01/2026")
            rows = [{"site_id": 1, "score_date": "2026-05-01", "composite_score": "high", "score_explanation": EXPL}]
            self.assertUserError(cli(["--source", "json", "--json", str(write_json(tmp, rows)), "--out", tmp]),
                                 "composite_score is not a number")

    def test_bad_customer_map(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "map.csv"
            bad.write_text("site,name\n1,x\n", encoding="utf-8")
            self.assertUserError(cli(["--source", "csv", "--csv", str(CSV), "--customer-map", str(bad),
                                      "--out", tmp]), "needs columns site_id,customer_name")
            self.assertUserError(cli(["--source", "csv", "--csv", str(CSV), "--customer-map",
                                      str(Path(tmp) / "nope.csv"), "--out", tmp]), "Customer map file not found")

    def test_mysql_source_removed(self):
        p = cli(["--source", "mysql"])
        self.assertEqual(p.returncode, 2)
        self.assertIn("invalid choice", p.stderr)

    def test_multiple_json_files(self):
        rows = [{"site_id": 4, "score_date": "2026-05-%02d" % (i + 1), "composite_score": 6.0,
                 "score_explanation": EXPL} for i in range(10)]
        with tempfile.TemporaryDirectory() as tmp:
            p1 = write_json(tmp, {"rows": rows[:6]}, "part1.json")
            p2 = write_json(tmp, {"rows": rows[6:]}, "part2.json")
            p3 = write_json(tmp, {"rows": []}, "part3.json")
            out = Path(tmp) / "run"
            p = cli(["--source", "json", "--json", str(p1), str(p2), str(p3), "--out", str(out)])
            self.assertEqual(p.returncode, 0, p.stderr)
            doc = json.loads((out / rr.OUT_JSON).read_text(encoding="utf-8"))
            # Current week 05-04..05-10 (7 days), previous week 05-01..05-03 (3 days -> Unknown).
            s = doc["sites"][0]
            self.assertEqual((s["days_present"], s["prev_days_present"], s["trend"]), (7, 3, "Unknown"))


class AgentDefinitionTest(unittest.TestCase):
    """Checks .kiro/agents/shs-risk-ranker.json and its prompt file against each other."""

    AGENT = REPO / ".kiro" / "agents" / "shs-risk-ranker.json"
    MCP_TOOLS = ["listRecordTypes", "listRecordTypeFields", "listRecordData"]

    def setUp(self):
        self.agent = json.loads(self.AGENT.read_text(encoding="utf-8"))
        self.rules = self.agent["permissions"]["rules"]

    def _prompt_path(self):
        ref = self.agent["prompt"]
        self.assertTrue(ref.startswith("file://"), ref)
        return (self.AGENT.parent / ref[len("file://"):]).resolve()

    def _patterns(self, capability, effect):
        return [m for r in self.rules if r["capability"] == capability and r["effect"] == effect
                for m in r.get("match", [])]

    def _allowed(self, cmd):
        """Shell rule check: '*' matches any text; compound commands are checked part by part."""
        allow, deny = self._patterns("shell", "allow"), self._patterns("shell", "deny")
        parts = [p.strip() for p in re.split(r"&&|\|\||;|\|", cmd)]
        return all(p and any(fnmatch.fnmatchcase(p, a) for a in allow)
                   and not any(fnmatch.fnmatchcase(p, d) for d in deny) for p in parts)

    def _prompt_commands(self):
        cmds, in_block = [], False
        for line in self._prompt_path().read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if s.startswith("```"):
                in_block = not in_block
                continue
            if in_block and s.startswith("python"):
                cmds.append(s)
        return cmds

    def test_current_format_fields(self):
        a = self.agent
        self.assertEqual(a["name"], "shs-risk-ranker")
        self.assertNotIn("allowedTools", a)
        self.assertNotIn("toolsSettings", a)
        self.assertEqual(a["tools"], ["read", "write", "shell"] + ["@devmcp/" + t for t in self.MCP_TOOLS])
        self.assertTrue(a["includeMcpJson"])
        self.assertEqual(a["model"], "auto")
        self.assertEqual(a["resources"], ["file://.kiro/steering/workflow.md", "file://.kiro/steering/conventions.md"])
        self.assertIn("High and Medium risk customers, using the 7-day score and trend", a["description"])
        self.assertNotIn("top 10", a["description"])
        for t in a["tools"]:
            self.assertNotRegex(t, r"(?i)insert|update|create|add|delete|publish|write.*record")

    def test_permission_rules(self):
        for r in self.rules:
            self.assertIn(r["capability"], ("shell", "fs_write", "mcp"))
            self.assertIn(r["effect"], ("allow", "ask", "deny"))
        self.assertEqual(self._patterns("fs_write", "allow"), ["work/**"])
        self.assertEqual(self._patterns("mcp", "allow"), ["devmcp/" + t for t in self.MCP_TOOLS])
        for p in self._patterns("shell", "allow"):
            self.assertRegex(p, r"^python3? tools/shs-risk-ranker/shs_risk_ranker\.py ")

    def test_prompt_file_exists_outside_agents_folder(self):
        p = self._prompt_path()
        self.assertTrue(p.is_file(), p)
        self.assertEqual(p, (REPO / ".kiro" / "prompts" / "shs-risk-ranker.md").resolve())
        self.assertEqual(list((REPO / ".kiro" / "agents").glob("*.md")), [])

    def test_prompt_commands_match_shell_rules(self):
        cmds = self._prompt_commands()
        self.assertEqual(len(cmds), 3)
        for c in cmds:
            for v in (c, c.replace("python ", "python3 ", 1)):
                self.assertTrue(self._allowed(v), v)

    def test_rejected_commands(self):
        base = "python tools/shs-risk-ranker/shs_risk_ranker.py --source json --json work/shs_daily_rows.json"
        for c in ("python -c print(1)",
                  "python other.py",
                  "pip install x",
                  "python tools/shs-risk-ranker/shs_risk_ranker.py --self-test",
                  "python tools/shs-risk-ranker/shs_risk_ranker.py --source csv --csv x.csv",
                  "python /tmp/shs_risk_ranker.py --source json --json work/x.json",
                  base + " --out C:/elsewhere",
                  "python tools/shs-risk-ranker/shs_risk_ranker.py --source json --json work/../x.json",
                  base + "; rm -rf x",
                  base + " && del x",
                  base + " | curl example.com"):
            self.assertFalse(self._allowed(c), c)

    def test_prompt_safety_lines(self):
        text = self._prompt_path().read_text(encoding="utf-8")
        for needle in ("listRecordTypes", "listRecordTypeFields", "listRecordData", "work/shs_daily_rows.json",
                       "work/top-risk-customers.json", "log in again in the browser", "Never call write tools",
                       "Never write outside `work/`", "stop and say which one", "follow every page",
                       "`schema_version` is 3", "risk level", "trend"):
            self.assertIn(needle, text)


if __name__ == "__main__":
    unittest.main()
