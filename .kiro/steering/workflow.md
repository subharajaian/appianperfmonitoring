---
inclusion: always
name: workflow
description: The SHS Risk Review four-agent workflow, its hand-off files and open items.
---
# SHS Risk Review Workflow

Order of work, each step reading the previous step's file:

1. **shs-risk-ranker** writes `work/top-risk-customers.md` (top 10 customers, risk score, risk areas).
2. **shs-evidence-collector** reads that file, calls Grafana MCP / AMP, saves evidence under
   `customers/<customer>/evidence/`.
3. **shs-healthcheck-analyst** reads that file, calls the Health Check API, writes
   `customers/<customer>/healthcheck-analysis.md`.
4. **shs-report-publisher** consolidates 1 to 3 into `customers/<customer>/report.md`, uploads it to
   the Appian environment through Dev MCP, and starts the architect approval workflow.

Rules:
- Only `shs-report-publisher` may reach Appian. Agents 1 to 3 are read-only against external systems.
- An agent that finds its input file missing stops and says which file; it never invents data.
- If a customer has no data from a source, record "no data" in that customer's file and continue.

## Open items (placeholders to resolve)

- [ ] Source of the risk score for agent 1 (SHS Appian record type, API, or file). `<TBD>`
- [ ] Grafana dashboards, queries and time window for evidence. `<TBD>`
- [ ] Health Check API endpoint, auth and the site id mapping per customer. `<TBD>`
- [ ] Report template and required sections. `<TBD>`
- [ ] Appian target: environment, application, upload folder, approval process model. `<TBD>`
- [ ] Architect approver group. `<TBD>`
