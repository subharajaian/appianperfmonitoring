# SHS Risk Review: Agent Workflow

Source: `SHS Agent Workflow Diagram.docx` (same folder).

```mermaid
flowchart LR
    A1["Agent 1: Risk ranker<br/>SHS daily score via Dev MCP (read only)<br/>High and Medium risk customers<br/>with 7-day score, trend and risk areas"] -->|work/top-risk-customers.md| A2
    A2["Agent 2: Evidence collector<br/>Grafana MCP / AMP"] -->|evidence files| A3
    A3["Agent 3: Health Check analyst<br/>Health Check API"] -->|healthcheck-analysis.md| A4
    A4["Agent 4: Report publisher<br/>Consolidate and report"] -->|Dev MCP| AP["Appian environment<br/>Architect approval workflow"]
```

## Hand-offs

| From | To | Artifact | Location |
|---|---|---|---|
| Agent 1 | Agent 2, 3 | Customer list with risk score and risk areas | `work/top-risk-customers.md` |
| Agent 2 | Agent 4 | Evidence files | `customers/<customer>/evidence/` |
| Agent 3 | Agent 4 | Analysis | `customers/<customer>/healthcheck-analysis.md` |
| Agent 4 | Appian | Report, then approval workflow | `customers/<customer>/report.md` |

The diagram shows Agent 2 and Agent 3 in sequence. They do not depend on each other, so they can
run in parallel once Agent 1 finishes. Confirm before changing the order.
