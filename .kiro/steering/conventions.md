---
inclusion: always
name: conventions
description: File naming, customer folder layout and data-handling rules for the SHS Risk Review workspace.
---
# Conventions

## Customer folder

`customers/<customer-slug>/` where the slug is lowercase, hyphen-separated (for example `acme-corp`).

```
customers/<customer-slug>/
  evidence/                    agent 2
  healthcheck-analysis.md      agent 3
  report.md                    agent 4
```

## Markdown hand-off files

Start each file with front matter so the next agent can read it without guessing:

```
---
customer: <customer-slug>
generated_by: <agent name>
generated_at: <ISO 8601 timestamp>
sources: [<source names>]
---
```

## Data handling

- Customer data stays under `customers/` and `work/`, which are gitignored. Do not copy it into
  steering, agent prompts or committed docs.
- Credentials come from environment variables. Never write them to a file, a log or a report.
- Report claims must cite their source file (evidence file or Health Check finding).
