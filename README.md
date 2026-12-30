# PS-APPIANPERFOS

Workspace for the **SHS Risk Review** agent workflow: find the highest-risk customers, gather
evidence and Health Check analysis for each, and produce a report that an architect approves in
Appian.

Source design: `docs/SHS Agent Workflow Diagram.docx`. Diagram and details: `docs/workflow.md`.

## The four agents

| # | Agent | Job | Output |
|---|---|---|---|
| 1 | `shs-risk-ranker` | Read SHS daily scores through Dev MCP (read tools only), run `tools/shs-risk-ranker/shs_risk_ranker.py` to get the High and Medium risk customers (7-day score and trend), with risk areas | `work/top-risk-customers.md` |
| 2 | `shs-evidence-collector` | Call Grafana MCP / AMP, pull evidence per customer | `customers/<customer>/evidence/` |
| 3 | `shs-healthcheck-analyst` | Call the Health Check API, write the analysis | `customers/<customer>/healthcheck-analysis.md` |
| 4 | `shs-report-publisher` | Consolidate, build the report, upload to Appian, start architect approval | `customers/<customer>/report.md` |

`shs-orchestrator` runs them in order. Agent 4 is the only one that reaches Appian (Dev MCP).

## Layout

```
.kiro/agents/      one JSON per agent
.kiro/prompts/     long agent prompts referenced from the agent JSON (shs-risk-ranker.md)
.kiro/steering/    workflow.md and conventions.md (always loaded)
.kiro/settings/    mcp.json (placeholders, no secrets)
docs/              source design and workflow diagram
tools/             scripts the agents run (tools/shs-risk-ranker/: agent 1 ranking script and tests)
work/              temporary hand-off files (contents gitignored)
customers/         per-customer output (contents gitignored)
```

## Setup (placeholders to fill in)

1. `.kiro/settings/mcp.json`: set the Grafana, Health Check and Dev MCP entries. Credentials come
   from environment variables, never from the file.
2. `.kiro/steering/workflow.md`: resolve the items under "Open items".
