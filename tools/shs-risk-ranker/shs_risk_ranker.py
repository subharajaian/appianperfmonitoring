#!/usr/bin/env python3
"""shs-risk-ranker (Agent 1): pick the top N customers by SHS (Site Health Score) risk.

Reads daily rows of the SHS daily score record type (a JSON file saved from
Dev MCP record data, or a CSV export), ranks sites by their mean
composite_score over a recent window, works out each site's top risk areas
from score_explanation, and writes work/top-risk-customers.md (the hand-off
for agents 2 and 3) and work/top-risk-customers.json (the same result,
machine-readable).

Deterministic, Python 3.8+ standard library only. See README.md for details.
"""

import argparse
import csv
import datetime as dt
import json
import re
import statistics
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent.parent
TESTS_DIR = HERE / "tests"
DEFAULT_OUT_DIR = REPO_ROOT / "work"
DEFAULT_CUSTOMER_MAP = DEFAULT_OUT_DIR / "site-customers.csv"
OUT_JSON = "top-risk-customers.json"
OUT_MD = "top-risk-customers.md"

AGENT_NAME = "shs-risk-ranker"
SCHEMA_VERSION = 2

# Source names written to the front matter of the markdown hand-off.
SOURCE_NAMES = {
    "json": "SHS daily score record type via Dev MCP",
    "csv": "SHS daily score CSV export",
}

# Signal labels written by the SHS daily score procedure.
SIGNAL_LABELS = [
    "CPU", "Exec Engine", "Work Poller", "HTTP", "SAIL/WebAPI", "Memory",
    "Design/Content", "Personalization", "Exec Serialisation", "Other Time",
    "Integrations",
]

# The four fields the ranker reads. All four must be present in the input.
FIELDS = ["site_id", "score_date", "composite_score", "score_explanation"]

# Keys that may hold the list of rows when a JSON file is an object, not a list.
JSON_LIST_KEYS = ["rows", "data", "records", "results", "items", "value", "values"]

CAVEATS = [
    "The composite score can go above 10. The procedure divides the summed signals by 7.5, "
    "but the signal weights add up to 15.3, so the theoretical maximum is about 20.4. "
    "Compare scores with each other, not with a 0-10 scale.",
    "The daily score has a floor of 1.0 (the procedure wraps it in GREATEST(1.0, ...)). "
    "A healthy site and a site with missing data can both show 1.0.",
    "Two multipliers scale the score down: the traffic multiplier (as low as 0.6x for quiet sites) "
    "and the automation multiplier (as low as 0.8x for sites where most calls are Web API rather than SAIL). "
    "A quiet or Web-API-heavy site can look healthier than its raw signals.",
    "Missing inputs score 0 points. A site with gaps in its metrics can look healthy because data is missing, "
    "not because it is fine.",
    "30-call rule: the daily SAIL, Integration and Web API average times are left empty when that day has "
    "fewer than 30 calls of that kind, and an empty value scores 0 points. Low-volume slowness is not counted.",
    "Busy hours (the top half of each day's hours, which several signals look at) are chosen by SAIL count. "
    "For sites whose load is mostly Web API or background processing, these may not be the hours with the most load.",
    "Work Poller limit in the score: on a day where every Work Poller thread reading is 0, every busy hour "
    "counts as 'at limit', which gives the full 1.6 Work Poller points on an idle day. "
    "High Work Poller points should be checked against the raw thread counts.",
]


class RankerError(Exception):
    """Configuration or input problem with a message meant for the user."""


# --------------------------------------------------------------------------
# Parsing helpers
# --------------------------------------------------------------------------

def _clean(value):
    """Return None for NULL/empty values, otherwise the stripped string (or the value itself)."""
    if value is None:
        return None
    if not isinstance(value, str):
        return value
    v = value.strip()
    if v == "" or v.upper() in ("NULL", "NONE"):
        return None
    return v


def _to_float(value, field="composite_score"):
    v = _clean(value)
    if v is None:
        return None
    if isinstance(v, bool):
        raise ValueError(f"{field} is not a number: {v!r}")
    try:
        return float(v)
    except (TypeError, ValueError):
        raise ValueError(f"{field} is not a number: {v!r}") from None


_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})(?:[T ].*|Z|[+-]\d{2}:?\d{2})?$")


def _to_date(value):
    """Accept a date, a datetime, 'YYYY-MM-DD', or an ISO datetime ('...T00:00:00Z', with offset, etc.).

    The calendar date as written is used; time and time zone are ignored.
    """
    v = _clean(value)
    if v is None:
        return None
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    m = _DATE_RE.match(str(v).strip())
    if not m:
        raise ValueError(f"score_date is not a YYYY-MM-DD date or ISO datetime: {v!r}")
    try:
        return dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        raise ValueError(f"score_date is not a valid date: {v!r}") from None


def _site_key(value):
    """Use an int site_id when it is numeric so sorting and JSON match the source."""
    v = _clean(value)
    if v is None:
        return None
    if isinstance(v, bool):
        return str(v)
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        return int(v) if v.is_integer() else str(v)
    s = str(v).strip()
    if s.isdigit():
        return int(s)
    if re.match(r"^\d+\.0+$", s):
        return int(s.split(".")[0])
    return s


_LINE_RE = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s+(.+?)\s*$")
_MULT_RE = re.compile(r"Traffic:\s*(-?\d+(?:\.\d+)?)x\s*,\s*Automation:\s*(-?\d+(?:\.\d+)?)x", re.I)


def parse_explanation(text):
    """Parse a score_explanation string.

    Returns (points_by_label, traffic_mult, automation_mult) or None when the
    text is empty/NULL. Labels missing from the text are not in the dict.
    Accepts real newlines or a literal backslash-n.
    """
    text = _clean(text)
    if text is None:
        return None
    text = str(text).replace("\\r", "").replace("\\n", "\n").replace("\r\n", "\n").replace("\r", "\n")
    body, _, tail = text.partition("---")
    points = {}
    for line in body.split("\n"):
        m = _LINE_RE.match(line)
        if m:
            points[m.group(2)] = points.get(m.group(2), 0.0) + float(m.group(1))
    traffic = automation = None
    m = _MULT_RE.search(tail)
    if m:
        traffic, automation = float(m.group(1)), float(m.group(2))
    if not points and traffic is None:
        return None
    return points, traffic, automation


# --------------------------------------------------------------------------
# Customer slug and name
# --------------------------------------------------------------------------

def slugify(name):
    """Lowercase, every run of non-alphanumerics becomes one hyphen, hyphens trimmed."""
    return re.sub(r"[^a-z0-9]+", "-", str(name).lower()).strip("-")


def customer_identity(site_id, customer_map):
    """Return (slug, name) for a site. Falls back to site-<id> / unknown (site <id>)."""
    name = customer_map.get(site_id)
    slug = slugify(name) if name else ""
    if not slug:
        return f"site-{slugify(site_id) or site_id}", f"unknown (site {site_id})"
    return slug, name


# --------------------------------------------------------------------------
# Field mapping
# --------------------------------------------------------------------------

def _norm(name):
    return re.sub(r"[^a-z0-9]", "", str(name).lower())


def parse_field_map(text):
    """Parse 'site_id=siteId,score_date=scoreDate' into {'site_id': 'siteId', ...}."""
    if not text:
        return {}
    out = {}
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        if "=" not in part:
            raise RankerError(f"--field-map entry {part!r} must look like site_id=yourFieldName")
        target, source = (x.strip() for x in part.split("=", 1))
        if target not in FIELDS:
            raise RankerError(f"--field-map: unknown field {target!r}. Use one of: {', '.join(FIELDS)}")
        if not source:
            raise RankerError(f"--field-map: no input field name given for {target}")
        out[target] = source
    return out


def resolve_fields(found, field_map=None, where="input"):
    """Map each of the 4 ranker fields to a field name in the input.

    Order: --field-map, exact name, then a loose match that ignores case,
    underscores and other punctuation, and prefixes such as 'SHS_SITE_DAILY_SCORE.'
    or 'shsDailyScore_'. Raises RankerError listing missing fields and the
    field names actually found.
    """
    field_map = field_map or {}
    found = list(found)
    mapping, problems = {}, []
    for target in FIELDS:
        if target in field_map:
            src = field_map[target]
            if src not in found:
                problems.append(f"{target}: --field-map names {src!r}, which is not in the {where}")
            else:
                mapping[target] = src
            continue
        if target in found:
            mapping[target] = target
            continue
        t = _norm(target)
        exact = [k for k in found if _norm(k) == t]
        if not exact:
            # Last segment after a separator, e.g. 'SHS_SITE_DAILY_SCORE.site_id' or 'fields/siteId'.
            exact = [k for k in found if _norm(re.split(r"[./!:\\]", str(k))[-1]) == t]
        if not exact:
            exact = [k for k in found if _norm(k).endswith(t)]
        if len(exact) == 1:
            mapping[target] = exact[0]
        elif len(exact) > 1:
            problems.append(f"{target}: more than one possible field ({', '.join(map(str, exact))}); "
                            f"pick one with --field-map {target}=<name>")
        else:
            problems.append(f"{target}: not found")
    if problems:
        shown = ", ".join(map(str, sorted(found, key=str)[:60])) or "(none)"
        if len(found) > 60:
            shown += f", ... ({len(found)} in total)"
        raise RankerError(
            f"The {where} is missing required field(s):\n  - " + "\n  - ".join(problems)
            + f"\nField names found: {shown}\n"
            "Fix the field names, or map them with --field-map, for example:\n"
            "  --field-map site_id=siteId,score_date=scoreDate,composite_score=compositeScore,"
            "score_explanation=scoreExplanation"
        )
    return mapping


def _normalise_rows(raw_rows, mapping, where):
    rows, skipped = [], 0
    for i, raw in enumerate(raw_rows, 1):
        try:
            row = {
                "site_id": _site_key(raw.get(mapping["site_id"])),
                "score_date": _to_date(raw.get(mapping["score_date"])),
                "composite_score": _to_float(raw.get(mapping["composite_score"])),
                "score_explanation": _clean(raw.get(mapping["score_explanation"])),
            }
        except ValueError as e:
            raise RankerError(f"{where}, row {i}: {e}") from None
        if row["site_id"] is None or row["score_date"] is None:
            skipped += 1
            continue
        rows.append(row)
    if skipped:
        print(f"WARNING: skipped {skipped} row(s) with no site_id or score_date.", file=sys.stderr)
    return rows


# --------------------------------------------------------------------------
# Loading rows
# --------------------------------------------------------------------------

def load_rows_csv(path, field_map=None, return_mapping=False):
    path = Path(path)
    if not path.is_file():
        raise RankerError(f"CSV file not found: {path}")
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            header = reader.fieldnames or []
            mapping = resolve_fields(header, field_map, where=f"CSV {path.name}")
            rows = _normalise_rows(reader, mapping, f"CSV {path.name}")
    except UnicodeDecodeError:
        raise RankerError(f"CSV {path} is not UTF-8 text.") from None
    except csv.Error as e:
        raise RankerError(f"CSV {path} could not be read: {e}") from None
    return (rows, mapping) if return_mapping else rows


def _find_row_list(doc, depth=0):
    """Return the list of row objects in a JSON document, or None."""
    if isinstance(doc, list):
        return doc
    if isinstance(doc, dict) and depth < 3:
        lower = {str(k).lower(): k for k in doc}
        for key in JSON_LIST_KEYS:
            if key in lower:
                found = _find_row_list(doc[lower[key]], depth + 1)
                if found is not None:
                    return found
    return None


def load_rows_json_files(paths, field_map=None):
    """Read one or more JSON files (for example page or part files) and combine their rows.

    Returns (rows, mapping); mapping is a dict when all files use the same field
    names, otherwise a list with one dict per file. A later row for the same
    (site_id, score_date) replaces an earlier one.
    """
    rows, mappings = [], []
    for p in paths:
        try:
            r, m = load_rows_json(p, field_map, return_mapping=True)
        except _EmptyJson:
            continue
        rows.extend(r)
        mappings.append(m)
    if not mappings:
        if len(paths) == 1:
            raise RankerError(f"JSON file {paths[0]} has 0 rows. Nothing to rank.")
        raise RankerError(f"All {len(paths)} JSON files have 0 rows. Nothing to rank.")
    same = all(m == mappings[0] for m in mappings)
    return rows, (mappings[0] if same else mappings)


class _EmptyJson(RankerError):
    pass


def load_rows_json(path, field_map=None, return_mapping=False):
    """Read a JSON file: a list of row objects, or an object with the list under
    'rows', 'data', 'records', 'results', 'items' or 'value' (nested up to 3 levels)."""
    path = Path(path)
    if not path.is_file():
        raise RankerError(f"JSON file not found: {path}")
    try:
        doc = json.loads(path.read_text(encoding="utf-8-sig"))
    except UnicodeDecodeError:
        raise RankerError(f"JSON file {path} is not UTF-8 text.") from None
    except ValueError as e:
        raise RankerError(f"JSON file {path} is not valid JSON: {e}") from None
    raw_rows = _find_row_list(doc)
    if raw_rows is None:
        keys = ", ".join(map(str, doc.keys())) if isinstance(doc, dict) else type(doc).__name__
        raise RankerError(
            f"JSON file {path} has no list of rows. Expected a list of objects, or an object with the list "
            f"under one of: {', '.join(JSON_LIST_KEYS)}. Top-level keys found: {keys or '(none)'}")
    if not raw_rows:
        raise _EmptyJson(f"JSON file {path} has 0 rows. Nothing to rank.")
    bad = [i for i, r in enumerate(raw_rows, 1) if not isinstance(r, dict)]
    if bad:
        raise RankerError(f"JSON file {path}: row {bad[0]} is not an object "
                          f"({len(bad)} row(s) are not objects). Each row must be {{\"field\": value, ...}}.")
    found = []
    for r in raw_rows:
        for k in r:
            if k not in found:
                found.append(k)
    mapping = resolve_fields(found, field_map, where=f"JSON file {path.name}")
    rows = _normalise_rows(raw_rows, mapping, f"JSON file {path.name}")
    return (rows, mapping) if return_mapping else rows


def load_customer_map(path):
    """Read a CSV with columns site_id,customer_name into {site_id: name}."""
    if not path:
        return {}
    path = Path(path)
    if not path.is_file():
        raise RankerError(f"Customer map file not found: {path}")
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            if not {"site_id", "customer_name"} <= set(reader.fieldnames or []):
                raise RankerError(f"Customer map {path} needs columns site_id,customer_name")
            return {_site_key(r["site_id"]): _clean(r["customer_name"])
                    for r in reader if _clean(r["site_id"])}
    except UnicodeDecodeError:
        raise RankerError(f"Customer map {path} is not UTF-8 text.") from None
    except csv.Error as e:
        raise RankerError(f"Customer map {path} could not be read: {e}") from None


# --------------------------------------------------------------------------
# Core logic (pure; used by every source and by the tests)
# --------------------------------------------------------------------------

def _r(x, nd=2):
    return None if x is None else round(x, nd)


def _threshold_key(t):
    return f"{t:g}"


def compute(rows, top_n=10, days=14, min_days=10, end_date=None, above=(5.0,), customer_map=None):
    """Rank sites.

    Returns (window_start, window_end, ranked_top_n, insufficient, eligible_count).
    """
    customer_map = customer_map or {}
    if end_date is None:
        dates = [r["score_date"] for r in rows]
        if not dates:
            return None, None, [], [], 0
        end_date = max(dates)
    start_date = end_date - dt.timedelta(days=days - 1)

    # One row per (site, date); a later duplicate replaces an earlier one.
    by_site = {}
    for r in rows:
        if start_date <= r["score_date"] <= end_date:
            by_site.setdefault(r["site_id"], {})[r["score_date"]] = r

    ranked, insufficient = [], []
    for site_id, day_rows in by_site.items():
        scored = sorted((r for r in day_rows.values() if r["composite_score"] is not None),
                        key=lambda r: r["score_date"])
        if len(scored) < min_days:
            slug, name = customer_identity(site_id, customer_map)
            insufficient.append({
                "site_id": site_id,
                "slug": slug,
                "name": name,
                "customer_name": customer_map.get(site_id),
                "days_present": len(scored),
                "rows_in_window": len(day_rows),
                "min_days_required": min_days,
            })
            continue
        ranked.append(_site_stats(site_id, day_rows, scored, above, customer_map))

    def sid(x):
        s = x["site_id"]
        return (0, s, "") if isinstance(s, int) else (1, 0, str(s))

    ranked.sort(key=lambda s: (-round(s["_mean"], 9), -s["max_score"], sid(s)))
    eligible = len(ranked)
    ranked = ranked[:top_n]
    for i, s in enumerate(ranked, 1):
        s["rank"] = i
        del s["_mean"]
    insufficient.sort(key=lambda s: (-s["days_present"], sid(s)))
    return start_date, end_date, ranked, insufficient, eligible


def _site_stats(site_id, day_rows, scored, above, customer_map):
    scores = [r["composite_score"] for r in scored]
    mean = sum(scores) / len(scores)
    latest = scored[-1]

    # Risk areas: average points per label over days that have an explanation.
    sums = {label: 0.0 for label in SIGNAL_LABELS}
    traffic, automation = [], []
    explained_days = 0
    for r in sorted(day_rows.values(), key=lambda r: r["score_date"]):
        if r["composite_score"] is None:
            continue
        parsed = parse_explanation(r["score_explanation"])
        if parsed is None:
            continue
        points, t, a = parsed
        explained_days += 1
        for label, p in points.items():
            sums[label] = sums.get(label, 0.0) + p
        if t is not None:
            traffic.append(t)
        if a is not None:
            automation.append(a)

    avg = {label: (v / explained_days if explained_days else 0.0) for label, v in sums.items()}
    total = sum(avg.values())
    order = sorted(avg.items(), key=lambda kv: (-round(kv[1], 9), kv[0]))
    top3 = [
        {"label": label, "avg_points": _r(p),
         "share_pct": _r(p / total * 100, 1) if total else None}
        for label, p in order[:3] if p > 0
    ]
    slug, name = customer_identity(site_id, customer_map)

    return {
        "rank": None,
        "site_id": site_id,
        "slug": slug,
        "name": name,
        "customer_name": customer_map.get(site_id),
        "days_present": len(scored),
        "rows_in_window": len(day_rows),
        "mean_score": _r(mean),
        "median_score": _r(statistics.median(scores)),
        "max_score": max(scores),
        "latest_score": latest["composite_score"],
        "latest_date": latest["score_date"].isoformat(),
        "days_above": {_threshold_key(t): sum(1 for s in scores if s > t) for t in above},
        "explanation_days": explained_days,
        "top_risk_areas": top3,
        "signal_avg_points": {k: _r(v) for k, v in avg.items()},
        "avg_total_points": _r(total),
        "avg_traffic_multiplier": _r(sum(traffic) / len(traffic)) if traffic else None,
        "avg_automation_multiplier": _r(sum(automation) / len(automation)) if automation else None,
        "_mean": mean,
    }


# --------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------

def _display_path(p):
    """Path relative to the repo root (forward slashes) when inside it, else absolute."""
    p = Path(p).resolve()
    try:
        return p.relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return str(p)


def build_document(source, start, end, ranked, insufficient, eligible, params):
    return {
        "agent": AGENT_NAME,
        "schema_version": SCHEMA_VERSION,
        "generated_at": dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat(),
        "source": source,
        "window": {
            "start_date": start.isoformat() if start else None,
            "end_date": end.isoformat() if end else None,
            "days": params["days"],
        },
        "parameters": params,
        "counts": {
            "sites_in_window": eligible + len(insufficient),
            "sites_eligible": eligible,
            "sites_ranked": len(ranked),
            "sites_insufficient": len(insufficient),
        },
        "sites": ranked,
        "insufficient_data": insufficient,
        "caveats": CAVEATS,
    }


def _fmt(x):
    return "-" if x is None else f"{x:g}" if isinstance(x, float) else str(x)


def _cell(text):
    """Keep a value from breaking a markdown table row."""
    return str(text).replace("|", "/").replace("\n", " ")


def render_markdown(doc):
    w, p = doc["window"], doc["parameters"]
    source_name = SOURCE_NAMES.get(doc["source"]["type"], doc["source"]["type"])
    lines = [
        "---",
        "customer: all",
        f"generated_by: {AGENT_NAME}",
        f"generated_at: {doc['generated_at']}",
        f"sources: [{source_name}]",
        "---",
        "",
        "# Top risk customers (SHS)",
        "",
        f"Window: {w['start_date']} to {w['end_date']} ({w['days']} days). "
        f"Ranked {doc['counts']['sites_ranked']} of {doc['counts']['sites_eligible']} sites with at least "
        f"{p['min_days']} scored days (top {p['top_n']} requested).",
        "",
        "Risk score is the 14-day mean of the daily SHS composite score (higher means more risk). "
        "Risk areas are the signals with the highest average points in score_explanation, "
        "before the traffic and automation multipliers.",
        "",
        "## Customers",
        "",
    ]
    if doc["sites"]:
        lines.append("| Rank | Slug | Name | Site ID | Risk score | Max | Days scored | Top risk areas (avg points) |")
        lines.append("|---|---|---|---|---|---|---|---|")
        for s in doc["sites"]:
            areas = ", ".join(f"{a['label']} {a['avg_points']:.2f}" for a in s["top_risk_areas"]) or "-"
            lines.append(
                f"| {s['rank']} | {_cell(s['slug'])} | {_cell(s['name'])} | {_cell(s['site_id'])} | "
                f"{s['mean_score']:.2f} | {_fmt(s['max_score'])} | {s['days_present']} | {areas} |"
            )
    else:
        lines.append("No site met the coverage rule in this window.")

    lines += ["", "## Insufficient data", ""]
    if doc["insufficient_data"]:
        lines.append(f"Sites with rows in the window but fewer than {p['min_days']} scored days. They are not ranked.")
        lines.append("")
        for s in doc["insufficient_data"]:
            lines.append(f"- {s['slug']} ({s['name']}), site {s['site_id']}: {s['days_present']} scored days, "
                         f"{s['rows_in_window']} rows in window")
    else:
        lines.append("None.")

    lines += ["", "## Caveats", ""] + [f"- {c}" for c in doc["caveats"]]
    lines += [
        "", "## How this was computed", "",
        f"{AGENT_NAME} read daily SHS score rows ({source_name}) for the {w['days']} days ending "
        f"{w['end_date']}. Sites with fewer than {p['min_days']} days that have a composite score were set "
        "aside as insufficient data. The rest were sorted by their mean daily composite score, then by "
        "maximum score, then by site_id, and the top ones kept. Top risk areas are the three signals with "
        "the highest average points, parsed from score_explanation over the days that have one; a signal "
        "missing on a day counts as 0 and signals with 0 average points are not listed. Customer slug and "
        "name come from the site-to-customer map when it has the site, otherwise site-<site_id>. "
        f"Full numbers are in {OUT_JSON}.",
        "",
    ]
    return "\n".join(lines)


def write_outputs(doc, out_dir):
    out_dir = Path(out_dir)
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        jp, mp = out_dir / OUT_JSON, out_dir / OUT_MD
        jp.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
        mp.write_text(render_markdown(doc), encoding="utf-8")
    except OSError as e:
        raise RankerError(f"Could not write outputs to {out_dir}: {e}") from None
    return jp, mp


# --------------------------------------------------------------------------
# Self-test
# --------------------------------------------------------------------------

def run_self_test():
    """Run the bundled unit tests (synthetic data only). Returns an exit code."""
    import unittest
    if not (TESTS_DIR / "test_shs_risk_ranker.py").is_file():
        print(f"ERROR: tests not found in {TESTS_DIR}", file=sys.stderr)
        return 2
    suite = unittest.defaultTestLoader.discover(str(TESTS_DIR), top_level_dir=str(TESTS_DIR))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    print("SELF-TEST PASSED" if result.wasSuccessful() else "SELF-TEST FAILED")
    return 0 if result.wasSuccessful() else 1


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def _parse_args(argv):
    ap = argparse.ArgumentParser(description="shs-risk-ranker: top N SHS risk customers over a recent window.")
    ap.add_argument("--self-test", action="store_true",
                    help="run the bundled tests on synthetic data and exit")
    ap.add_argument("--source", choices=["json", "csv"],
                    help="json = rows saved from Dev MCP record data, csv = offline export")
    ap.add_argument("--json", nargs="+", metavar="FILE",
                    help="one or more JSON files of daily score rows (required with --source json)")
    ap.add_argument("--csv", help="path to a CSV export of daily score rows (required with --source csv)")
    ap.add_argument("--field-map",
                    help="map input field names to ranker names, e.g. "
                         "site_id=siteId,score_date=scoreDate,composite_score=compositeScore,"
                         "score_explanation=scoreExplanation")
    ap.add_argument("--top", type=int, default=10, help="number of sites to rank (default 10)")
    ap.add_argument("--days", type=int, default=14, help="window length in days (default 14)")
    ap.add_argument("--min-days", type=int, default=10,
                    help="minimum scored days in the window for a site to be ranked (default 10)")
    ap.add_argument("--end-date", help="last day of the window, YYYY-MM-DD (default: latest score_date)")
    ap.add_argument("--above", default="5.0",
                    help="comma-separated score thresholds for 'days above' counts (default 5.0)")
    ap.add_argument("--customer-map",
                    help="CSV with columns site_id,customer_name "
                         "(default: work/site-customers.csv if it exists)")
    ap.add_argument("--out", help="output folder (default: work/ at the repo root)")
    a = ap.parse_args(argv)
    if a.self_test:
        return a
    if not a.source:
        ap.error("--source is required (json or csv), or use --self-test")
    if a.source == "json" and not a.json:
        ap.error("--json is required with --source json")
    if a.source == "csv" and not a.csv:
        ap.error("--csv is required with --source csv")
    if a.top < 1 or a.days < 1 or a.min_days < 0:
        ap.error("--top and --days must be >= 1, --min-days >= 0")
    if a.min_days > a.days:
        ap.error("--min-days cannot be larger than --days")
    try:
        a.end_date = dt.date.fromisoformat(a.end_date) if a.end_date else None
    except ValueError:
        ap.error(f"--end-date must be YYYY-MM-DD, got {a.end_date!r}")
    try:
        a.above = [float(x) for x in a.above.split(",") if x.strip()]
    except ValueError:
        ap.error(f"--above must be comma-separated numbers, got {a.above!r}")
    return a


def main(argv=None):
    a = _parse_args(sys.argv[1:] if argv is None else argv)
    if a.self_test:
        return run_self_test()
    try:
        cmap_path = a.customer_map or (DEFAULT_CUSTOMER_MAP if DEFAULT_CUSTOMER_MAP.is_file() else None)
        cmap = load_customer_map(cmap_path)
        fmap = parse_field_map(a.field_map)
        if a.source == "json":
            rows, mapping = load_rows_json_files(a.json, fmap)
            paths = [_display_path(p) for p in a.json]
            source = {"type": "json", "name": SOURCE_NAMES["json"],
                      "path": paths[0] if len(paths) == 1 else paths, "fields": mapping}
        else:
            rows, mapping = load_rows_csv(a.csv, fmap, return_mapping=True)
            source = {"type": "csv", "name": SOURCE_NAMES["csv"], "path": _display_path(a.csv), "fields": mapping}
        if not rows:
            raise RankerError(f"No usable rows in the {a.source} input (0 rows with a site_id and score_date). "
                              "Nothing to rank.")

        start, end, ranked, insufficient, eligible = compute(
            rows, top_n=a.top, days=a.days, min_days=a.min_days, end_date=a.end_date,
            above=a.above, customer_map=cmap)

        params = {
            "top_n": a.top, "days": a.days, "min_days": a.min_days,
            "end_date_given": a.end_date.isoformat() if a.end_date else None,
            "above": a.above, "customer_map": _display_path(cmap_path) if cmap_path else None,
        }
        doc = build_document(source, start, end, ranked, insufficient, eligible, params)
        out = Path(a.out) if a.out else DEFAULT_OUT_DIR
        jp, mp = write_outputs(doc, out)
    except RankerError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2

    print(f"Window {start} to {end}: {eligible} eligible, {len(insufficient)} insufficient.")
    if not ranked:
        print("WARNING: no site had enough scored days in the window; nothing was ranked.", file=sys.stderr)
    for s in ranked:
        print(f"  {s['rank']:>2}. {s['slug']}  site {s['site_id']}  mean {s['mean_score']:.2f}  "
              f"max {_fmt(s['max_score'])}")
    print(f"Wrote {jp}")
    print(f"Wrote {mp}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
