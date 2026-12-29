# Usage declaration

## Models used by the agent
| Provider | Default model id | Override |
|---|---|---|
| Google Gemini | `gemini-flash-latest` (an alias; record the resolved version you run) | `LLM_MODEL` |
| Ollama (local, open model) | `qwen3.5:4b` (check the model licence) | `LLM_MODEL` |
| Anthropic | `claude-sonnet-5-6` | `LLM_MODEL` |

## Token and tool-call totals
Every investigation saves a trace in `traces/`. Run `python -m rca.usage` and paste the output here.

**Totals:** see `submission/USAGE_TOTALS.md`, generated from real runs.

## AI assistance in development
Most of the code, tests and documents in this repository were generated with Claude (Anthropic) and assembled and reviewed by the team. Tokens used for development are not included above.

## External services
The chosen LLM API; on GCP also BigQuery, Cloud Logging, and GitHub (read only).
