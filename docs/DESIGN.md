# Design: read-only incident investigation agent

## 1. Goal
Given an abnormal signal, say whether it is a real incident, and if so what broke, where, why, how severe, with evidence a human can check. The agent advises; it never changes anything.

## 2. Flow
```mermaid
flowchart LR
  S[Signal: detector or human] --> O[Orient: lineage, changes, runs, errors, APIs]
  O --> H[Competing hypotheses]
  H --> I[Pick the most discriminating tool call]
  I --> U[Update hypotheses] --> I
  U --> K[Skeptic and timing check] --> V[Verdict]
  V --> R[Diagnosis, causal chain, timeline, severity, trace]
```

## 3. Components
| Component | Role |
|---|---|
| `rca/detect` | Statistical detection (volume, freshness, nulls, duplicates, distributions, totals, runs, logs, APIs). No LLM, no table names in code. |
| `rca/connectors` | One tool interface for local files and GCP (BigQuery, Cloud Logging, GitHub, API GET). A new system is a new connector. |
| `rca/agent` | Investigation loop, confidence, severity, timeline. |
| `rca/llm` | Gemini, Claude and mock behind one `complete_json` method. |
| `sim`, `evals` | Generated incidents with hidden ground truth, and scoring. |

## 4. Accuracy and grounding
- At least four hypotheses, including business change and false alarm.
- Confidence is computed by code: direct evidence 0.30, timing 0.20, lineage 0.20, rivals rejected 0.20, independent sources 0.10, minus contradictions. Below 0.55, or with nothing confirmed, the answer is **inconclusive** and lists what is missing.
- Each causal-chain step must cite retrieved evidence ids; steps with invented ids are dropped. The free-text summary is model-written and should be read with the chain.
- Severity comes from the size of the deviation and the number of downstream tables. The timeline is built from evidence timestamps.

## 5. Safety
- SQL is parsed and only a single read query is allowed; DuckDB opens read-only with external access off; BigQuery queries are byte-capped.
- GCP uses a viewer-only service account (`infra/`).
- Logs, diffs and data are treated as untrusted data, never instructions.
- Secrets, e-mails, phone numbers, ID numbers and named personal fields are masked. This is pattern-based, so free-text names are not caught.

## 6. Limits
- Not yet run against a live model or a live GCP project.
- The detector often names a related table rather than the exact one.
- Test worlds are simulated and static.
- "Send back" records the comment; it does not yet re-run the investigation.

## 7. Human approval gate
Each diagnosis produces an approval package (JSON and Markdown) with cited evidence, proposed change, risks, impact, validation and rollback. It stays pending until a person approves, rejects or sends it back. The agent applies nothing.
