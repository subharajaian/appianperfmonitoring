"""Tests for shs_risk_ranker.py. All data is synthetic.

Run from the repo root:
    python -m unittest discover -s tools/shs-risk-ranker/tests -v
or:
    python tools/shs-risk-ranker/shs_risk_ranker.py --self-test

synthetic_daily_score.csv (window 2026-03-01..2026-03-14, 14 days):
  1001  13 x 8.0 + 9.0 on the last day; a 15.0 day on 2026-02-20 outside the window;
        one day with an empty explanation; explanations list only some labels
  1002  7 x 5.0 then 7 x 7.0      -> mean 6.0, max 7.0
  1003  same values, other order  -> full tie with 1002, site_id decides
  1004  12 x 6.0, one 3.0, one 9.0 -> mean 6.0, max 9.0 (beats 1002/1003 on max)
  1005  14 rows, 6 NULL scores (8 scored days, all 10.0) -> insufficient
  1006  14 rows, 2 NULL scores (literal NULL and empty), NULL explanations -> 12 days
  1007  9 days of 12.0 -> insufficient

../examples/sample_rows.json: the dry-run sample (6 synthetic sites, 2001-2006),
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


def run(**kw):
    return rr.compute(rr.load_rows_csv(CSV), **kw)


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


class RankingTest(unittest.TestCase):
    def setUp(self):
        self.start, self.end, self.ranked, self.insufficient, self.eligible = run()
        self.by_id = {s["site_id"]: s for s in self.ranked}

    def test_window(self):
        self.assertEqual(self.start, dt.date(2026, 3, 1))
        self.assertEqual(self.end, dt.date(2026, 3, 14))

    def test_order_and_tie_breaks(self):
        # 1004 ties 1002/1003 on mean (6.0) but wins on max; 1002 beats 1003 on site_id.
        self.assertEqual([s["site_id"] for s in self.ranked], [1001, 1004, 1002, 1003, 1006])
        self.assertEqual([s["rank"] for s in self.ranked], [1, 2, 3, 4, 5])
        self.assertEqual(self.eligible, 5)

    def test_coverage_exclusion(self):
        ins = [(s["site_id"], s["days_present"], s["rows_in_window"]) for s in self.insufficient]
        self.assertEqual(ins, [(1007, 9, 9), (1005, 8, 14)])
        self.assertNotIn(1005, self.by_id)

    def test_stats_with_out_of_window_row(self):
        s = self.by_id[1001]
        self.assertEqual(s["days_present"], 14)
        self.assertEqual(s["mean_score"], round(113 / 14, 2))
        self.assertEqual(s["median_score"], 8.0)
        self.assertEqual(s["max_score"], 9.0)  # 15.0 on 2026-02-20 is outside the window
        self.assertEqual(s["latest_score"], 9.0)
        self.assertEqual(s["latest_date"], "2026-03-14")
        self.assertEqual(s["days_above"], {"5": 14})

    def test_null_scores(self):
        s = self.by_id[1006]
        self.assertEqual((s["days_present"], s["rows_in_window"]), (12, 14))
        self.assertEqual(s["mean_score"], 4.0)
        self.assertEqual(s["days_above"], {"5": 0})
        self.assertEqual(s["explanation_days"], 0)
        self.assertEqual(s["top_risk_areas"], [])
        self.assertIsNone(s["avg_traffic_multiplier"])

    def test_risk_area_averaging(self):
        s = self.by_id[1001]
        # 13 explained days: 12 x (HTTP 3.0, WP 1.6, Memory 1.0, CPU 0.0) + 1 x (CPU 2.4, HTTP 2.0, WP 1.6).
        self.assertEqual(s["explanation_days"], 13)
        self.assertEqual([a["label"] for a in s["top_risk_areas"]], ["HTTP", "Work Poller", "Memory"])
        self.assertEqual(s["top_risk_areas"][0]["avg_points"], round(38 / 13, 2))
        self.assertEqual(s["top_risk_areas"][1]["avg_points"], 1.6)
        self.assertEqual(s["top_risk_areas"][2]["avg_points"], round(12 / 13, 2))
        self.assertEqual(s["signal_avg_points"]["CPU"], round(2.4 / 13, 2))
        self.assertEqual(s["signal_avg_points"]["Integrations"], 0.0)
        self.assertEqual(s["top_risk_areas"][0]["share_pct"], round(38 / 73.2 * 100, 1))
        self.assertEqual(s["avg_traffic_multiplier"], round(12.8 / 13, 2))
        self.assertEqual(s["avg_automation_multiplier"], round(10.6 / 13, 2))

    def test_full_explanation_shares(self):
        s = self.by_id[1004]
        self.assertEqual([(a["label"], a["avg_points"], a["share_pct"]) for a in s["top_risk_areas"]],
                         [("Exec Engine", 2.0, 57.1), ("HTTP", 1.0, 28.6), ("CPU", 0.5, 14.3)])

    def test_no_flags_in_schema_v2(self):
        self.assertEqual(rr.SCHEMA_VERSION, 2)
        for s in self.ranked:
            self.assertNotIn("flags", s)

    def test_parameters(self):
        _, _, ranked, _, _ = run(top_n=3)
        self.assertEqual([s["site_id"] for s in ranked], [1001, 1004, 1002])
        # Lower coverage bar lets 1007 (9 x 12.0) and 1005 (8 x 10.0) in at the top.
        _, _, ranked, ins, _ = run(min_days=8)
        self.assertEqual([s["site_id"] for s in ranked[:2]], [1007, 1005])
        self.assertEqual(ins, [])
        # Earlier end date: window 2026-02-25..2026-03-10 -> 1001 has 10 days (Feb 20 still outside).
        start, end, ranked, _, _ = run(end_date=dt.date(2026, 3, 10))
        self.assertEqual((start, end), (dt.date(2026, 2, 25), dt.date(2026, 3, 10)))
        self.assertEqual(next(s for s in ranked if s["site_id"] == 1001)["days_present"], 10)
        _, _, ranked, _, _ = run(above=(5.0, 7.0))
        self.assertEqual(ranked[2]["days_above"], {"5": 7, "7": 0})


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
        _, _, ranked, ins, _ = run(customer_map={1001: "Example Co", 1005: "Gap Co"})
        self.assertEqual((ranked[0]["slug"], ranked[0]["name"], ranked[0]["customer_name"]),
                         ("example-co", "Example Co", "Example Co"))
        self.assertEqual((ranked[1]["slug"], ranked[1]["name"], ranked[1]["customer_name"]),
                         ("site-1004", "unknown (site 1004)", None))
        self.assertEqual((ins[1]["slug"], ins[1]["name"]), ("gap-co", "Gap Co"))
        self.assertEqual((ins[0]["slug"], ins[0]["name"]), ("site-1007", "unknown (site 1007)"))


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
        start, end, ranked, ins, eligible = rr.compute(rr.load_rows_json(SAMPLE_JSON))
        self.assertEqual((start, end), (dt.date(2026, 3, 1), dt.date(2026, 3, 14)))
        self.assertEqual([(s["site_id"], s["mean_score"], s["max_score"]) for s in ranked],
                         [(2001, 5.19, 5.4), (2002, 5.19, 5.4), (2006, 3.5, 3.7), (2003, 2.82, 3.0), (2004, 1.0, 1.0)])
        self.assertEqual([(a["label"], a["avg_points"]) for a in ranked[0]["top_risk_areas"]],
                         [("HTTP", 2.59), ("Memory", 1.6), ("CPU", 0.8)])
        self.assertEqual([(s["site_id"], s["days_present"]) for s in ins], [(2005, 8)])
        self.assertEqual(eligible, 5)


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
        self.assertNotIn("flags", text)

    def test_csv_end_to_end_with_customer_map(self):
        with tempfile.TemporaryDirectory() as tmp:
            cmap = Path(tmp) / "map.csv"
            cmap.write_text("site_id,customer_name\n1001,Example Co\n1005,Gap Co\n", encoding="utf-8")
            out = Path(tmp) / "run"
            p = cli(["--source", "csv", "--csv", str(CSV), "--top", "3",
                     "--customer-map", str(cmap), "--out", str(out)])
            self.assertEqual(p.returncode, 0, p.stderr)
            doc = json.loads((out / rr.OUT_JSON).read_text(encoding="utf-8"))
            self.assertEqual((doc["agent"], doc["schema_version"]), ("shs-risk-ranker", 2))
            self.assertEqual(doc["counts"], {"sites_in_window": 7, "sites_eligible": 5,
                                             "sites_ranked": 3, "sites_insufficient": 2})
            self.assertEqual(doc["sites"][0]["customer_name"], "Example Co")
            self.assertEqual(doc["sites"][0]["slug"], "example-co")
            self.assertIsNone(doc["sites"][1]["customer_name"])
            self.assertEqual(doc["sites"][1]["slug"], "site-1004")
            self.assertEqual(doc["insufficient_data"][1]["customer_name"], "Gap Co")
            md = (out / rr.OUT_MD).read_text(encoding="utf-8")
            self.assertIn("| 1 | example-co | Example Co | 1001 | 8.07 | 9 | 14 | HTTP 2.92, Work Poller 1.60, "
                          "Memory 0.92 |", md)
            self.assertIn("| 2 | site-1004 | unknown (site 1004) | 1004 | 6.00 | 9 | 14 |", md)
            self.assertIn("sources: [SHS daily score CSV export]", md)
            self.assertIn("## Caveats", md)
            self.assertIn("- gap-co (Gap Co), site 1005: 8 scored days", md)

    def test_json_end_to_end_sample_markdown_format(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "run"
            p = cli(["--source", "json", "--json", str(SAMPLE_JSON), "--customer-map", str(empty_map(tmp)),
                     "--out", str(out)])
            self.assertEqual(p.returncode, 0, p.stderr)
            doc = json.loads((out / rr.OUT_JSON).read_text(encoding="utf-8"))
            self.assertEqual(doc["source"]["type"], "json")
            self.assertEqual(doc["source"]["path"], "tools/shs-risk-ranker/examples/sample_rows.json")
            self.assertEqual(doc["counts"], {"sites_in_window": 6, "sites_eligible": 5,
                                             "sites_ranked": 5, "sites_insufficient": 1})
            md = (out / rr.OUT_MD).read_text(encoding="utf-8")
            lines = md.splitlines()
            self.assertEqual(lines[0], "---")
            self.assertEqual(lines[1:3], ["customer: all", "generated_by: shs-risk-ranker"])
            self.assertRegex(lines[3], r"^generated_at: \d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00$")
            self.assertEqual(lines[4:6], ["sources: [SHS daily score record type via Dev MCP]", "---"])
            self.assertEqual(dt.datetime.fromisoformat(lines[3].split(": ", 1)[1]).utcoffset(), dt.timedelta(0))
            self.assertIn("| Rank | Slug | Name | Site ID | Risk score | Max | Days scored | "
                          "Top risk areas (avg points) |", md)
            self.assertIn("| 1 | site-2001 | unknown (site 2001) | 2001 | 5.19 | 5.4 | 14 | "
                          "HTTP 2.59, Memory 1.60, CPU 0.80 |", md)
            for section in ("## Insufficient data", "## Caveats", "## How this was computed"):
                self.assertIn(section, md)
            self.assertIn("- site-2005 (unknown (site 2005)), site 2005: 8 scored days", md)

    def test_json_camel_case_cli(self):
        rows = [{"siteId": 3, "scoreDate": "2026-05-%02dT00:00:00Z" % (i + 1), "compositeScore": "4.0",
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
        rows = [{"site_id": 4, "score_date": "2026-05-%02d" % (i + 1), "composite_score": 3.0,
                 "score_explanation": EXPL} for i in range(10)]
        with tempfile.TemporaryDirectory() as tmp:
            p1 = write_json(tmp, {"rows": rows[:6]}, "part1.json")
            p2 = write_json(tmp, {"rows": rows[6:]}, "part2.json")
            p3 = write_json(tmp, {"rows": []}, "part3.json")
            out = Path(tmp) / "run"
            p = cli(["--source", "json", "--json", str(p1), str(p2), str(p3), "--out", str(out)])
            self.assertEqual(p.returncode, 0, p.stderr)
            doc = json.loads((out / rr.OUT_JSON).read_text(encoding="utf-8"))
            self.assertEqual(doc["sites"][0]["days_present"], 10)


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
                       "Never write outside `work/`", "stop and say which one", "follow every page"):
            self.assertIn(needle, text)


if __name__ == "__main__":
    unittest.main()
