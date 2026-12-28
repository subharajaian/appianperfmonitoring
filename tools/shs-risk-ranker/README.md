# shs-risk-ranker tool (Agent 1)

`shs_risk_ranker.py` ranks customers by SHS (Site Health Score) risk. The `shs-risk-ranker` agent
reads the SHS daily score rows through Dev MCP, saves them to `work/shs_daily_rows.json`, and runs
this script. The script does all the ranking. It is deterministic and tested. The agent never
computes numbers itself.

Outputs, both in `work/` at the repo root:

- `work/top-risk-customers.md`: the hand-off for agents 2 and 3 (front matter, then one row per customer).
- `work/top-risk-customers.json`: the same result with all numbers, for agents that need them.

## Files

```text
tools/shs-risk-ranker/
  shs_risk_ranker.py            the ranking script (Python 3.8+, standard library only)
  README.md                     this file
  examples/
    sample_rows.json            synthetic sample input for a dry run
  tests/
    test_shs_risk_ranker.py     unit tests (synthetic data only)
    synthetic_daily_score.csv   7 synthetic sites used by the tests
```

The agent config is `.kiro/agents/shs-risk-ranker.json`. Its prompt is `.kiro/prompts/shs-risk-ranker.md`.

## Prerequisites

- Python 3.8 or later, as `python` or `python3`. No packages to install.
- For the real run: the Dev MCP entry in `.kiro/settings/mcp.json` with the server key `devmcp`,
  and browser login to Dev MCP (you type your username and password in the browser when asked).

## Quick start

Run these from the repo root (use `python3` if `python` is not found):

```text
python tools/shs-risk-ranker/shs_risk_ranker.py --self-test
python tools/shs-risk-ranker/shs_risk_ranker.py --source json --json tools/shs-risk-ranker/examples/sample_rows.json
```

1. The self-test runs the unit tests on synthetic data. It ends with `SELF-TEST PASSED`.
2. The dry run ranks the synthetic sample and writes `work/top-risk-customers.md` and
   `work/top-risk-customers.json`. Exit code 0. Add `--out <folder>` to write somewhere else.
3. The real run: start the `shs-risk-ranker` agent (or the `shs-orchestrator`) and ask it to run
   agent 1. Log in to Dev MCP in the browser when asked. The agent finds the SHS daily score
   record type, maps the 4 fields, reads the last 21 days of rows (all pages), saves them to
   `work/shs_daily_rows.json`, runs the script, checks the output, and reports. If it finds more
   than one candidate record type or field, it asks you.

You can also run the tests with `python -m unittest discover -s tools/shs-risk-ranker/tests -v`.

### Expected dry-run output

`examples/sample_rows.json` holds 6 synthetic sites (2001 to 2006) for 2026-03-01 to 2026-03-14.
Without a customer map the script prints:

```text
Window 2026-03-01 to 2026-03-14: 5 eligible, 1 insufficient.
   1. site-2001  site 2001  mean 5.19  max 5.4
   2. site-2002  site 2002  mean 5.19  max 5.4
   3. site-2006  site 2006  mean 3.50  max 3.7
   4. site-2003  site 2003  mean 2.82  max 3
   5. site-2004  site 2004  mean 1.00  max 1
```

- Site 2001 is first with top areas HTTP 2.59, Memory 1.60, CPU 0.80.
- Sites 2001 and 2002 tie on mean and max, so site_id decides.
- Site 2006 has 2 null scores (12 scored days) and one day with no explanation.
- Site 2004 sits at the 1.0 floor.
- Site 2005 has only 8 days, so it is listed under insufficient data.

The dry run writes into `work/`, which is gitignored. Delete the two files afterwards if you do
not want sample output lying around.

## Customer slug and name

SHS rows carry a `site_id`, not a customer name. The script maps sites to customers with an
optional CSV with columns `site_id,customer_name`:

- Default path: `work/site-customers.csv`, used when it exists. It is customer data, so it stays
  in `work/` (gitignored). Pass `--customer-map <file>` to use another file.
- Slug: the customer name lowercased, every run of characters other than `a-z` and `0-9` replaced
  by one hyphen, hyphens trimmed from both ends. `ACME, Corp. (EU)` becomes `acme-corp-eu`.
- No entry for a site (or no map): slug `site-<site_id>`, name `unknown (site <site_id>)`.

## Options

| Option | Default | Meaning |
|---|---|---|
| `--self-test` | - | run the unit tests and exit |
| `--source` | (required) | `json` (rows saved from Dev MCP) or `csv` (offline export) |
| `--json FILE [FILE ...]` | - | one or more JSON files (needed with `--source json`) |
| `--csv FILE` | - | CSV file (needed with `--source csv`) |
| `--field-map` | auto | `ranker_name=your_name` pairs, comma-separated |
| `--top` | 10 | number of customers to rank |
| `--days` | 14 | window length in days |
| `--min-days` | 10 | scored days a site needs to be ranked |
| `--end-date` | latest `score_date` in the data | last day of the window, `YYYY-MM-DD` |
| `--above` | `5.0` | thresholds for the "days above" counts in the JSON, comma-separated |
| `--customer-map` | `work/site-customers.csv` if it exists | CSV with columns `site_id,customer_name` |
| `--out` | `work/` at the repo root | output folder; files there are overwritten |

The agent always runs the script without `--out`, so its output lands in `work/`.

## Inputs

The script needs 4 fields per row of the SHS daily score record type (one row per site per day):

| Field | Meaning |
|---|---|
| `site_id` | the site's ID |
| `score_date` | the day |
| `composite_score` | the daily SHS score; higher means more risk; null means no score that day |
| `score_explanation` | one `<points> <Label>` line per signal, then `---`, then `Traffic: <x>x, Automation: <y>x` |

The 11 signal labels are CPU, Exec Engine, Work Poller, HTTP, SAIL/WebAPI, Memory,
Design/Content, Personalization, Exec Serialisation, Other Time, Integrations.

What the JSON reader accepts:

- A list of row objects, or an object with the list under `rows`, `data`, `records`, `results`,
  `items` or `value` (nested up to 3 levels).
- Field names that differ in case, underscores or prefix (for example `siteId`, `SCORE_DATE`,
  `SHS_SITE_DAILY_SCORE.composite_score`) are matched automatically. Use `--field-map` when a
  name is ambiguous or different.
- Dates as `YYYY-MM-DD`, a date with a zone (`2026-11-17Z`, `2026-11-17+05:30`, the form Appian
  uses for Date values in JSON), or ISO datetimes (`2026-11-17T00:00:00Z`, with an offset, or
  with a space). The calendar date as written is used; time and time zone are ignored.
- Numbers as numbers or strings. `null`, empty and `"NULL"` count as missing.
- `score_explanation` with real newlines or a literal `\n`.
- Several files (`--json a.json b.json`). A later row for the same site and day replaces an earlier one.

## Outputs

`work/top-risk-customers.md` starts with the front matter from `.kiro/steering/conventions.md`:

```text
---
customer: all
generated_by: shs-risk-ranker
generated_at: <ISO 8601 UTC timestamp>
sources: [SHS daily score record type via Dev MCP]
---
```

`customer` is `all` because this file lists every ranked customer. With `--source csv` the
source reads `SHS daily score CSV export`. Then:

- **Customers**: one row per ranked customer: rank, slug, name, site ID, risk score (14-day mean
  composite score, 2 decimals), max, days scored, top risk areas (label and average points).
- **Insufficient data**: sites with rows in the window but too few scored days. Listed, not ranked.
- **Caveats**: known limits of the SHS score.
- **How this was computed**.

`work/top-risk-customers.json`, schema version 2:

| Field | Meaning |
|---|---|
| `agent`, `schema_version`, `generated_at` | `"shs-risk-ranker"`, `2`, UTC time |
| `source` | `type` (`json` or `csv`), `name`, `path`, and `fields` (ranker name -> input field name) |
| `window` | `start_date`, `end_date`, `days` |
| `parameters` | `top_n`, `days`, `min_days`, `end_date_given`, `above`, `customer_map` |
| `counts` | `sites_in_window`, `sites_eligible`, `sites_ranked`, `sites_insufficient` |
| `sites[]` | ranked customers, rank 1 first (see below) |
| `insufficient_data[]` | `site_id`, `slug`, `name`, `customer_name`, `days_present`, `rows_in_window`, `min_days_required` |
| `caveats[]` | known limits of the SHS score, plain English |

Each `sites[]` entry: `rank`, `site_id`, `slug`, `name`, `customer_name` (from the map, else
null), `days_present`, `rows_in_window`, `mean_score`, `median_score`, `max_score`,
`latest_score`, `latest_date`, `days_above` (threshold -> count), `explanation_days`,
`top_risk_areas[]` (`label`, `avg_points`, `share_pct`; up to 3, zero-point labels left out),
`signal_avg_points` (all 11 labels), `avg_total_points`, `avg_traffic_multiplier`,
`avg_automation_multiplier`.

## How ranking works

1. Window: the 14 days ending at the latest `score_date` in the data (or `--end-date`).
2. Coverage: a site needs at least 10 days with a score in the window. Sites with fewer are
   listed under insufficient data, not ranked, never dropped.
3. Order: mean score (high first), then max score (high first), then `site_id` (low first).
   The top 10 are kept.
4. Risk areas: points per label are averaged over the days that have an explanation. A label
   missing on a day counts as 0. The 3 labels with the highest average are the top risk areas;
   labels with 0 average points are left out.
5. Days above: the number of scored days strictly above each `--above` threshold (default 5.0).

## Troubleshooting

| Problem | What you see | What to do |
|---|---|---|
| Missing fields | `ERROR: The JSON file ... is missing required field(s)` with the field names found | Check the record type. Map the names with `--field-map`. |
| Field names differ | same error, or "more than one possible field" | Use `--field-map site_id=<name>,score_date=<name>,...` |
| Wrong record type | odd field names, or no scores | Tell the agent the right record type name. It asks when unsure. |
| 0 rows | `ERROR: ... has 0 rows. Nothing to rank.` or the agent stops after reading | Check the record type, the date range, and that SHS data is loaded. |
| Login expired | Dev MCP auth, 401 or session errors | Log in again in the browser window Dev MCP opens, then let the agent retry. |
| `python` not found | shell says the command is not found (on Windows it may open the Microsoft Store) | Use `python3`, or install Python 3.8+ and add it to PATH. |
| Agent cannot call the tools | tool not found for `@devmcp/...` | Check that the Dev MCP key in `.kiro/settings/mcp.json` is `devmcp`. |
| Command blocked or asks for approval | the agent cannot run the script | Run from the repo root with the exact relative command in the prompt. The agent rules allow only `python`/`python3 tools/shs-risk-ranker/shs_risk_ranker.py --source json --json work/...`. |
| Bad JSON | `ERROR: JSON file ... is not valid JSON: ...` | Fix the file; the message gives the line and column. |
| Bad date or number | `ERROR: ..., row N: score_date is not ...` | Fix that row in the input. |

Exit codes: 0 = success, 2 = input or setup problem (message starts with `ERROR:`).

## Known limits of the SHS score

- The score can go above 10 (theoretical maximum about 20.4). Compare sites with each other.
- The score has a floor of 1.0. A healthy site and a site with missing data can both show 1.0.
- Missing inputs score 0 points, so data gaps can make a site look healthy.
- 30-call rule: SAIL, Integration and Web API average times are left empty when a day has
  fewer than 30 such calls, and then score 0.
- Traffic (down to 0.6x) and automation (down to 0.8x) multipliers lower the score of quiet or
  Web-API-heavy sites.
- Busy hours are picked by SAIL count, which may miss load on Web-API-heavy or batch-heavy sites.
- A day where every Work Poller thread reading is 0 gets the full 1.6 Work Poller points.
  Check high Work Poller points against the raw thread counts.

## What is and is not tested

- Tested (unit tests, synthetic data): ranking, tie breaks, coverage, risk areas, JSON/CSV
  reading, field matching, dates, slugs and the customer map, the markdown hand-off format,
  error messages, the agent config, and that the shell rules in the agent config match the
  commands in the prompt.
- Not tested: the Dev MCP part (the record type name, the `listRecordData` filter and paging
  arguments, login). The prompt tells the agent to discover these and ask when unsure.
