# Read-only RCA agent for data platforms

From an abnormal signal, the agent reports what went wrong, where and why, with confidence and cited evidence.

```mermaid
flowchart LR
  U[CLI / Streamlit] --> D[Detector]
  U --> A[Agent loop]
  D --> S
  A <--> L[LLM]
  A --> C[Read-only connectors]
  C --> S[(GCP or local DuckDB + files)]
  A --> R[Diagnosis + evidence]
```

## One-command setup
Set `GEMINI_API_KEY` (or `ANTHROPIC_API_KEY`), then:
```bash
python run.py
```
It installs into `.venv`, builds a demo incident and opens the app. In the app click **Detect signals**, choose **Detected**, then **Investigate**.
Traces are saved in `traces/`. See `docs/DESIGN.md`, `docs/USAGE_DECLARATION.md` and `docs/REPRODUCIBILITY.md`.

## Submission artefacts
With a model key set, run `.venv/bin/python -m rca.submit` (Windows: `.venv\\Scripts\\python -m rca.submit`). It writes reasoning traces, approval packages (JSON and Markdown) and token totals to `submission/`. Commit that folder.

A decision is recorded with `python -m rca.approval submission/approvals/AP-....json approve --reviewer NAME`, or with the buttons in the app. The agent never applies a fix.

## Local quickstart (Python 3.11+)
```bash
pip install -r requirements.txt
export GEMINI_API_KEY=...   # see .env.example; export variables, .env is not auto-loaded
python -c "import sim,pathlib; print(sim.generate_world(sim.list_scenarios('dev')[0], pathlib.Path('world')))"
python -m rca detect --config PRINTED_PATH
python -m rca investigate --config PRINTED_PATH
python -m rca investigate --config PRINTED_PATH --signal "revenue dropped today" --asset table:analytics.daily_revenue
streamlit run ui/app.py
python -m evals.run --split dev --seeds 3 --llm-provider gemini --model NAME
```
The generated `config.yaml` uses Gemini. To use Claude, set `llm: {provider: anthropic, model: ""}` in it and export `ANTHROPIC_API_KEY`. `provider: mock` runs offline but always answers "inconclusive".

Use `--split holdout` for the held-out set. Evaluation writes markdown and JSON reports to `evals/results/`.

Tests: `python -m pytest tests` (several minutes, mostly world generation).

## Status
- Tests run on Python 3.12 with scripted models. No run against a live LLM or a live GCP project yet.
- Detector only, 5 seeds. Development: incident raised 53/55, exact table 31/55, false alarms 0/5. Holdout: raised 21/25, exact table 10/25, false alarms 0/5. One duplicate-check rule may have been informed by a holdout run.
- Agent diagnosis accuracy is not measured, and confidence scores are not calibrated.

## GCP setup
```bash
bash infra/setup.sh PROJECT_ID                      # as project admin
DEMO_ADMIN_KEY_FILE=/safe/admin.json python demo/seed.py --project PROJECT_ID
python infra/prove_readonly.py --project PROJECT_ID --table demo_raw.orders
gcloud auth application-default login \
  --impersonate-service-account=rca-viewer@PROJECT_ID.iam.gserviceaccount.com
python -m rca investigate --config gcp.yaml
```
`gcp.yaml`:
```yaml
mode: gcp
gcp: {project_id: PROJECT_ID, location: US, datasets: [demo_raw, demo_analytics], log_filter: "", max_bytes_billed: 1000000000}
llm: {provider: gemini, model: ""}
```
The seed needs billing enabled (it uses DML) and overwrites tables in `demo_raw` and `demo_analytics`. Use a throwaway project.

## Docker
```bash
docker build -t rca .
docker run -p 8501:8501 -e GEMINI_API_KEY -v "$PWD/world:/app/world" rca
```
Keep key files out of the build directory. The UI has no login; do not expose it publicly.

Slides: `docs/presentation.pptx`.
