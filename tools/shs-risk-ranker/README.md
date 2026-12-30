# shs-risk-ranker tool (Agent 1)

`shs_risk_ranker.py` classifies customers as High, Medium or Low SHS (Site Health Score) risk,
from each site's average score over the last 7 days and its trend against the 7 days before.
The `shs-risk-ranker` agent reads the SHS daily score rows through Dev MCP, saves them to
`work/shs_daily_rows.json`, and runs this script. The script does all the classification. It is
deterministic and tested. The agent never computes numbers or levels itself.

Outputs, both in `work/` at the repo root:

- `work/top-risk-customers.md`: the hand-off for agents 2 and 3 (front matter, then one row per
  High or Medium risk customer).
- `work/top-risk-customers.json`: the same result with all numbers, including the Low risk sites,
  for agents that need them.

## Files

```text
tools/shs-risk-ranker/
  shs_risk_ranker.py            the classification script (Python 3.8+, standard library only)
  README.md                     this file
  examples/
    sample_rows.json            synthetic sample input for a dry run
  tests/
    test_shs_risk_ranker.py     unit tests (synthetic data only)
    synthetic_daily_score.csv   10 synthetic sites used by the tests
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
2. The dry run classifies the synthetic sample and writes `work/top-risk-customers.md` and
   `work/top-risk-customers.json`. Exit code 0. Add `--out <folder>` to write somewhere else.
3. The real run: start the `shs-risk-ranker` agent (or the `shs-orchestrator`) and ask it to run
   agent 1. Log in to Dev MCP in the browser when asked. The agent finds the SHS daily score
   record type, maps the 4 fields, reads the rows from the last 21 days (all pages; the script
   uses the latest 14 days of them), saves them to `work/shs_daily_rows.json`, runs the script,
   checks the output, and reports. If it finds more than one candidate record type or field, it
   asks you.

You can also run the tests with `python -m unittest discover -s tools/shs-risk-ranker/tests -v`.

### Expected dry-run output

`examples/sample_rows.json` holds 8 synthetic sites (2001 to 2008) for 2026-03-01 to 2026-03-14.
Without a customer map the script prints:

```text
Current week 2026-03-08 to 2026-03-14, previous week 2026-03-01 to 2026-03-07: 2 High, 2 Medium, 3 Low, 1 insufficient.
   1. High   site-2005  site 2005  avg 7.70  prev -  change -  Unknown
   2. High   site-2007  site 2007  avg 5.50  prev 4.00  change +1.50  Rising
   3. Medium site-2001  site 2001  avg 5.20  prev 5.17  change +0.03  Stable
   4. Medium site-2002  site 2002  avg 5.20  prev 5.17  change +0.03  Stable
```

- Site 2005 scores 7.70, at or above the High level. It has only 1 scored day in the previous
  week, so its trend is Unknown and the score level alone decides.
- Site 2007 scores 5.50 (Medium level) and rose by 1.50 from 4.00, so a Rising trend makes it High.
- Sites 2001 and 2002 tie on score (5.20) and max (5.4), so site_id decides. Site 2001's top
  areas are HTTP 2.60, Memory 1.60, CPU 0.80.
- Sites 2006 (3.53), 2003 (2.83) and 2004 (1.00, the floor) are Low risk with a Stable trend.
  They are counted in the markdown and listed in `low_risk` in the JSON.
- Site 2008 has only 3 scored days in the current week, so it is listed under insufficient data.

The dry run writes into `work/`, which is gitignored. Delete the two files afterwards if you do
not want sample output lying around.

## How classification works

1. Window: the end date is the latest `score_date` in the data (or `--end-date`). The current
   week is the 7 days ending on that date. The previous week is the 7 days before it. The script
   uses 14 days of data in total.
2. Coverage: a site needs at least 5 days with a score in the current week. Sites with fewer are
   listed under insufficient data, not classified, never dropped.
3. Score: the mean daily `composite_score` over the current week. The previous score is the mean
   over the previous week. Change = score minus previous score, computed from the unrounded
   averages, so it can differ by 0.01 from the difference of the two rounded averages shown
   (for example 6.19 and 6.01 with a change of +0.17).
4. Trend: Rising if the change is +0.5 or more, Falling if it is -0.5 or less, Stable otherwise.
   Unknown when the previous week has fewer than 4 scored days. Comparisons use the unrounded
   values (output is rounded to 2 decimals).
5. Score level: High if the score is 7.0 or more, Medium from 5.0 to below 7.0, Low below 5.0.
6. Risk level, from the score level and the trend:

   | Score level | Rising | Stable | Falling | Unknown |
   |---|---|---|---|---|
   | High (score >= 7.0) | High | High | High | High |
   | Medium (5.0 <= score < 7.0) | High | Medium | Medium | Medium |
   | Low, 4.0 <= score < 5.0 | Medium | Low | Low | Low |
   | Low, score < 4.0 | Low | Low | Low | Low |

   In words:
   - Score 7.0 or more: High risk, whatever the trend.
   - Score from 5.0 to below 7.0: High risk if the trend is Rising, otherwise Medium.
   - Score below 5.0: Medium risk if the trend is Rising and the score is 4.0 or more, otherwise Low.

   4.0 is the rising floor (`--rising-floor`). Without it, a very low score that rises a little
   (for example 1.26 to 1.79) would be labelled Medium risk. A trend can raise a level by one
   step. It never lowers a level.
7. Order: all High and Medium risk sites are listed, High first, then Medium. Within a level:
   score (high first), then max score (high first), then `site_id` (low first). The rank is the
   position in that list. There is no top-N cap unless you pass `--top`.
8. Risk areas: points per label are averaged over the current-week days that have an
   explanation. A label missing on a day counts as 0. The 3 labels with the highest average are
   the top risk areas; labels with 0 average points are left out.
9. Days above: the number of current-week scored days strictly above each `--above` threshold
   (default 5.0).

The thresholds 7.0, 5.0, 0.5 and 4.0 are provisional placeholders, not team-defined values. Change
them with `--high`, `--medium`, `--trend-threshold` and `--rising-floor`. The 7-day week follows the PB&RD
Automation V2 Phase 2 design (weekly trigger, metrics for up to 7 days, 2 weeks of input data).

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
| `--days` | 7 | length of the current week and of the previous week, in days |
| `--min-days` | 5 | scored days a site needs in the current week to be classified (at most `--days`) |
| `--prev-min-days` | 4 | scored days needed in the previous week for a trend, else Unknown (at most `--days`) |
| `--high` | 7.0 (provisional) | score at or above which the score level is High |
| `--medium` | 5.0 (provisional) | score at or above which the score level is Medium; must be lower than `--high` |
| `--trend-threshold` | 0.5 (provisional) | change at or beyond which the trend is Rising or Falling; 0 or more |
| `--rising-floor` | 4.0 (provisional) | lowest score at which a Low-level site with a Rising trend becomes Medium; 0 or more and at most `--medium` |
| `--top` | no cap | optional cap on the number of High and Medium sites listed |
| `--end-date` | latest `score_date` in the data | last day of the current week, `YYYY-MM-DD` |
| `--above` | `5.0` | thresholds for the "days above" counts in the JSON, comma-separated |
| `--customer-map` | `work/site-customers.csv` if it exists | CSV with columns `site_id,customer_name` |
| `--out` | `work/` at the repo root | output folder; files there are overwritten |

Invalid settings (for example `--medium` not lower than `--high`, a negative `--trend-threshold`,
a `--rising-floor` below 0 or above `--medium`, or `--min-days` larger than `--days`) stop the script with exit code 2 and a message.

The agent always runs the script without `--out` and without the classification options, so it
uses the defaults and its output lands in `work/`.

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

`customer` is `all` because this file lists every High and Medium risk customer. With
`--source csv` the source reads `SHS daily score CSV export`. Then:

- The current and previous week, the counts, and a "Classification settings (provisional)" line
  with the High, Medium and trend thresholds, the rising floor, and the 3 rules in plain words.
- **Customers**: one row per High or Medium risk customer, with these columns: Rank, Slug, Name,
  Site ID, Risk, Avg last 7 days, Avg previous 7 days, Change, Trend, Max, Days scored, and Top
  risk areas (avg points). Numbers have 2 decimals; a missing previous average or change shows `-`.
- **Low risk**: the number of Low risk sites (`Low risk: N sites`). They are in the JSON.
- **Insufficient data**: sites with rows in the 14 days but too few scored days in the current
  week. Listed, not classified.
- **Caveats**: known limits of the SHS score and of the classification.
- **How this was computed**.

`work/top-risk-customers.json`, schema version 3:

| Field | Meaning |
|---|---|
| `agent`, `schema_version`, `generated_at` | `"shs-risk-ranker"`, `3`, UTC time |
| `source` | `type` (`json` or `csv`), `name`, `path`, and `fields` (ranker name -> input field name) |
| `window` | `start_date`, `end_date`, `days` (the current week), `previous_start_date`, `previous_end_date` |
| `classification` | `high`, `medium`, `trend_threshold`, `rising_floor`, `days`, `min_days`, `prev_min_days`, `rules` (plain words), `note` (the thresholds are provisional placeholders) |
| `parameters` | `top_n` (null = no cap), `days`, `min_days`, `prev_min_days`, `high`, `medium`, `trend_threshold`, `rising_floor`, `end_date_given`, `above`, `customer_map` |
| `counts` | `sites_in_window`, `sites_classified`, `high_risk`, `medium_risk`, `low_risk`, `sites_listed`, `sites_insufficient` |
| `sites[]` | High then Medium risk customers, rank 1 first (see below) |
| `low_risk[]` | `site_id`, `slug`, `name`, `score`, `trend`; ordered by score, then max, then `site_id` |
| `insufficient_data[]` | `site_id`, `slug`, `name`, `customer_name`, `days_present`, `rows_in_window`, `prev_days_present`, `min_days_required` |
| `caveats[]` | known limits of the SHS score and the classification, plain English |

Each `sites[]` entry: `rank`, `site_id`, `slug`, `name`, `customer_name` (from the map, else
null), `risk_level`, `score_level`, `score`, `prev_score` (null when the trend is Unknown),
`change` (null when Unknown), `trend` (`Rising`, `Stable`, `Falling` or `Unknown`), `max_score`,
`median_score`, `latest_score`, `latest_date`, `days_present` (current week),
`prev_days_present`, `rows_in_window` (current week), `days_above` (threshold -> count),
`explanation_days`, `top_risk_areas[]` (`label`, `avg_points`, `share_pct`; up to 3, zero-point
labels left out), `signal_avg_points` (all 11 labels), `avg_total_points`,
`avg_traffic_multiplier`, `avg_automation_multiplier`. Everything except `prev_score`, `change`
and `trend` is for the current week.

Schema version 3 replaces version 2: `mean_score` became `score`, the 14-day window became two
7-day weeks, the top-10 cap is gone, and `sites_eligible`/`sites_ranked` became the risk-level counts.
`rising_floor` was later added to `classification` and `parameters`. It is a new field only, so the
schema version stays 3; readers that ignore unknown fields are not affected.

## Troubleshooting

| Problem | What you see | What to do |
|---|---|---|
| Missing fields | `ERROR: The JSON file ... is missing required field(s)` with the field names found | Check the record type. Map the names with `--field-map`. |
| Field names differ | same error, or "more than one possible field" | Use `--field-map site_id=<name>,score_date=<name>,...` |
| Wrong record type | odd field names, or no scores | Tell the agent the right record type name. It asks when unsure. |
| 0 rows | `ERROR: ... has 0 rows. Nothing to rank.` or the agent stops after reading | Check the record type, the date range, and that SHS data is loaded. |
| Many sites with trend Unknown | `prev_days_present` below 4 | The previous week has gaps. Read more days, or check that SHS data is loaded for that week. |
| Bad classification option | `error: --medium (...) must be lower than --high (...)` or `error: --rising-floor (...) cannot be higher than --medium (...)`, and exit code 2 | Fix the option values. |
| Login expired | Dev MCP auth, 401 or session errors | Log in again in the browser window Dev MCP opens, then let the agent retry. |
| `python` not found | shell says the command is not found (on Windows it may open the Microsoft Store) | Use `python3`, or install Python 3.8+ and add it to PATH. |
| Agent cannot call the tools | tool not found for `@devmcp/...` | Check that the Dev MCP key in `.kiro/settings/mcp.json` is `devmcp`. |
| Command blocked or asks for approval | the agent cannot run the script | Run from the repo root with the exact relative command in the prompt. The agent rules allow only `python`/`python3 tools/shs-risk-ranker/shs_risk_ranker.py --source json --json work/...`. |
| Bad JSON | `ERROR: JSON file ... is not valid JSON: ...` | Fix the file; the message gives the line and column. |
| Bad date or number | `ERROR: ..., row N: score_date is not ...` | Fix that row in the input. |

Exit codes: 0 = success, 2 = input or setup problem (message starts with `ERROR:` or `error:`).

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
- The risk thresholds are provisional placeholders, not team-defined values.
- The trend compares two 7-day averages. One week can be noise.

## What is and is not tested

- Tested (unit tests, synthetic data): all 9 score level x trend cells plus Unknown, Low + Rising
  above, exactly at and below the rising floor, a custom `--rising-floor`, the
  boundaries exactly at the High and Medium levels and at +/- the trend threshold, current-week
  coverage, the Unknown trend, the order (High before Medium, then score, max, site_id), the
  Low risk count and array, `--top`, invalid settings, the schema v3 fields, risk areas, JSON/CSV
  reading, field matching, dates, slugs and the customer map, the markdown hand-off format and
  columns, error messages, the agent config, and that the shell rules in the agent config match
  the commands in the prompt.
- Not tested: the Dev MCP part (the record type name, the `listRecordData` filter and paging
  arguments, login). The prompt tells the agent to discover these and ask when unsure.
