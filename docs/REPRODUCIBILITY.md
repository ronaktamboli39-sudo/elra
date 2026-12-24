# Reproducibility

- **Prompts:** `rca/agent/investigate.py`; response schemas in `rca/agent/schemas.py`.
- **Seeds:** simulated worlds are deterministic for a given scenario id and `--seed` / `--seeds`.
- **Model settings:** Gemini uses temperature 0; Claude uses the API default. LLM output can still differ between runs.
- **Configuration:** each world's `config.yaml`; detector thresholds are `DEFAULTS` in `rca/detect/engine.py`; tool-call budget defaults to 30.
- **Library versions:** minimum versions in `requirements.txt`.

## Open-source libraries
| Library | Licence |
|---|---|
| pydantic, PyYAML, jsonschema, DuckDB, sqlglot, pytest | MIT |
| Streamlit, google-genai, anthropic, google-auth, google-cloud-bigquery, google-cloud-logging | Apache-2.0 |
