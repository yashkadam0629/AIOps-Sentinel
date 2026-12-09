# AIOps Sentinel

**Autonomous IT operations and incident response, built with multiple AI agents.**

AIOps Sentinel watches a running system, detects incidents and investigates them with eight specialised agents orchestrated by **LangGraph**. It then proposes a recovery action, asks a human for approval when the action is risky, executes it, verifies the service recovered and writes the incident report. Every resolved incident goes into a memory that later investigations retrieve.

![Investigation page](docs/screenshots/investigation.png)

## Screenshots

Captured from the running application.

| Dashboard | Approvals |
|---|---|
| ![Dashboard](docs/screenshots/dashboard.png) | ![Approvals](docs/screenshots/approval.png) |
| **Simulation Lab** | **Monitoring** |
| ![Simulation Lab](docs/screenshots/simulation-lab.png) | ![Monitoring](docs/screenshots/monitoring.png) |
| **Analytics** | **Agents** |
| ![Analytics](docs/screenshots/analytics.png) | ![Agents](docs/screenshots/agents.png) |

## What makes it different

- **Evidence first.** Every conclusion cites evidence by ID: a metric, a real log line, a document chunk or a diagnostic result. A cause backed by only one kind of evidence is capped at 60% confidence. A cause backed only by generic symptoms is capped at 30%.
- **Deterministic first, LLM second.** Detection, anomaly statistics, log clustering and hypothesis scoring are done in Python. The LLM writes explanations and summaries, never the numbers that drive decisions.
- **Safe remediation.** Only 9 allow-listed Python functions can change anything, never LLM-generated commands. High-risk actions always need an approver; no setting can change this. Every action has a timeout, retries and an audit trail.
- **Verifiable accuracy.** Every simulation stores its injected fault as hidden ground truth, and the agents' diagnosis is scored against it. In the test suite the agents find the right cause in 10 out of 10 scenarios at two different severities.
- **Durable human-in-the-loop.** Approvals use LangGraph `interrupt()` with a PostgreSQL checkpointer, so a workflow waiting for approval survives a server restart (this is tested).
- **Runs for free.** With the built-in mock LLM, everything works without an API key. Gemini, OpenAI, Claude or a local Ollama model plug in through `.env`.
- **Retrieval-based learning.** Resolved incidents are stored and retrieved for future investigations. The underlying LLM is never trained or fine-tuned.

## Architecture

```text
Browser (HTML, CSS, vanilla JS)  --REST + WebSocket-->  FastAPI backend (one Python process)
                                                         |- API routers (JWT auth, roles, rate limits)
                                                         |- Event bus -> Postgres timeline + WebSocket push
                                                         |- Scheduler: monitoring 15 s, metric history 60 s, risk forecast 5 min
                                                         |- LangGraph workflow (8 agents, Postgres checkpoints)
                                                         |- Sources: live (Prometheus/logs/Docker) | synthetic | replay
                                                         |- RAG + incident memory (ChromaDB)
                                                         |- Remediation: allow-list, policy engine, executor, verifier
Docker Compose: PostgreSQL · ChromaDB · Prometheus · Grafana · ShopStack demo (4 services + DB + load generator)
```

The workflow looks like this:

```text
monitoring -> [incident?] -> create_incident -> anomaly_detection -> log_analysis -> rag_knowledge -> root_cause
root_cause -> [enough evidence?] --no--> diagnostics (read-only, max 2 rounds) -> root_cause ... -> escalate
           --yes--> plan_remediation -> [needs approval?] -> human_approval (interrupt) -> execute -> verify
verify -> [recovered?] -> report -> store_memory
       \-> next untried action | re-investigate once (cause excluded) | escalate -> report
```

More detail: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) · API: [docs/API.md](docs/API.md) · Demo script: [docs/DEMO_SCENARIOS.md](docs/DEMO_SCENARIOS.md)

## The eight agents

Each agent lives in its own file in `backend/agents/`.

| Agent | What it does |
| --- | --- |
| Monitoring | Applies detection rules with consecutive-sample checks, assigns severity P1–P4 and groups related alerts using the dependency graph |
| Anomaly Detection | Runs z-score, EWMA, linear trend and Isolation Forest checks; the LLM only explains the results |
| Log Analysis | Turns log lines into templates, clusters them and classifies them with regular expressions; the LLM labels only unknown clusters; findings cite real log line IDs |
| RAG Knowledge | Retrieves runbooks and similar past incidents, always marked as historical rather than proof |
| Root Cause | Scores 11 causes against weighted evidence signatures, ranks them, checks for enough evidence and asks for diagnostics when there isn't |
| Remediation | Maps the cause to allow-listed actions, applies the safety policy and executes approved actions |
| Reporting | Writes the report as JSON, HTML (Jinja2) and PDF (ReportLab); the LLM writes only the summary and recommendations |
| Predictive Analysis | Projects resource trends forward, gives an 80% time window for hitting a limit and labels it as an estimate |

---

## Quick start on Windows

**Prerequisites:**

- [Python 3.11+](https://www.python.org/downloads/) (3.12 recommended). Tick **Add python.exe to PATH** during install.
- [Docker Desktop](https://www.docker.com/products/docker-desktop/) with the WSL 2 backend, running.

Run every command from the project folder in **PowerShell**.

### 1. Install

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r backend\requirements.txt
```

If PowerShell blocks the activation script, run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once.

### 2. Configure

```powershell
python scripts\setup.py
```

This creates `.env` with a random `SECRET_KEY` and random passwords for four demo users (admin, approver, operator, viewer) and Grafana. **It prints them once, so save them.**

To use a real LLM, edit `.env` (for example `LLM_PROVIDER=gemini` and `GOOGLE_API_KEY=...`), then install the matching package (`pip install langchain-google-genai`). Leave `LLM_PROVIDER=mock` to run without any key.

### 3. Start the services

```powershell
docker compose --env-file .env -f infrastructure\docker-compose.yml up -d --build
```

The first run downloads the images and builds ShopStack, which takes a few minutes. To start only the platform services without the demo system, append `postgres chromadb prometheus grafana` to the command.

### 4. Create the database and load sample data

```powershell
alembic upgrade head
python scripts\seed_database.py
python scripts\seed_knowledge.py
```

`seed_knowledge.py` indexes 7 runbooks and records 8 past incidents. The first run downloads the local embedding model (about 80 MB).

### 5. Run

```powershell
python run.py
```

Use `python run.py`, not `uvicorn` directly: it sets the event loop the PostgreSQL driver needs on Windows.

| What | Where |
| --- | --- |
| Dashboard | http://127.0.0.1:8000 (sign in with a demo user) |
| API docs (Swagger) | http://127.0.0.1:8000/docs |
| Grafana (user `admin`) | http://localhost:3000 |
| Prometheus | http://localhost:9090 |

### 6. Try it

1. Open **Simulation Lab**, pick *Database connection pool exhaustion*, choose **P1** and click **Trigger incident**.
2. Watch the agents work. When they propose `reset_db_pool`, open the incident and click **Approve and execute** (sign in as the approver or operator).
3. The incident resolves once verification passes. Open the report or download the PDF.

**Synthetic** mode runs inside the backend and needs no Docker. **Live** mode injects a real fault into the ShopStack containers, and Prometheus picks it up; expect detection within about a minute. See [docs/DEMO_SCENARIOS.md](docs/DEMO_SCENARIOS.md) for all 10 scenarios.

### 7. Run the tests

```powershell
$env:AIOPS_MIGRATE_TEST_DB="1"; alembic upgrade head; Remove-Item Env:AIOPS_MIGRATE_TEST_DB
pytest
```

- 124 tests run with the mock LLM and an offline embedder, so they never spend API credits.
- Tests marked `db` need the PostgreSQL container and are skipped automatically without it.
- `pytest -m "not db"` runs only the tests that need no services.

### Stop or reset

```powershell
docker compose --env-file .env -f infrastructure\docker-compose.yml down       # keep data
docker compose --env-file .env -f infrastructure\docker-compose.yml down -v    # delete all data
```

---

## Roles

| Role | Can |
| --- | --- |
| viewer | Read everything |
| operator | Also: run simulations, upload documents, approve **low-risk** actions, draft runbooks, replay incidents |
| approver | Also: approve **high-risk** actions (restart, rollback, scale, recovery scripts) and approve runbooks |
| admin | Also: manage users, delete documents |

## Configuration

Everything is in `.env`; see `.env.example` for each setting and its default. The main ones:

| Setting | Default | Meaning |
| --- | --- | --- |
| `LLM_PROVIDER` | `mock` | `mock`, `gemini`, `openai`, `anthropic` or `ollama` |
| `EMBEDDING_PROVIDER` | `onnx` | Local MiniLM, or `hash` (offline), `openai`, `gemini`. Changing it requires `python scripts\reindex.py` |
| `SIMULATION_MODE` | `auto` | Uses live telemetry when ShopStack is being scraped, synthetic otherwise |
| `AUTO_REMEDIATE_LOW_RISK` | `false` | When `true`, low-risk actions that match `backend/rules/action_policy.yaml` run without approval |
| `SLACK_WEBHOOK_URL`, `SMTP_*` | empty | Notification channels; notifications are always logged and shown in the timeline |

Detection thresholds are in `backend/rules/detection_rules.yaml`. LLM prices for cost estimates are in `backend/rules/pricing.yaml`, which ships unpriced on purpose: fill in your provider's rates.

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| Health shows `postgresql: unreachable` | Docker Desktop isn't running, or step 3 wasn't run |
| `migrations not applied` | `alembic upgrade head` |
| Port 5432 already in use | Set `POSTGRES_PORT=5433` in `.env` and run step 3 again |
| Mode stays "synthetic" with ShopStack running | Check http://localhost:9090/targets: the four ShopStack jobs must be `UP` |
| Embedding download fails (no internet) | Set `EMBEDDING_PROVIDER=hash` and run `python scripts\reindex.py` |
| `NotImplementedError` from asyncio | Start with `python run.py` |

## Project layout

```text
backend/
  agents/            8 agents + base_agent.py
  orchestration/     LangGraph graph, state, nodes, workflow manager, checkpointer, runtime
  api/               REST + WebSocket routers
  models/ schemas/   SQLAlchemy models (21 tables), Pydantic schemas
  services/          incidents, knowledge, reports, notifications, prioritisation, runbooks, replay, cause catalogue
  rag/ memory/       document loading, embeddings, ChromaDB, retrieval, incident memory
  remediation/       allow-listed actions, registry, executor, verifier, diagnostics
  security/          JWT, roles, action policy
  simulation/        topology, 10 scenarios, synthetic environment, live chaos, simulation engine
  sources/           telemetry interfaces + live and synthetic adapters
  infrastructure/    Prometheus client, Docker manager, health checks, app metrics
  rules/             detection rules, action policy, LLM prices
  tests/             unit + integration (pytest)
frontend/            11 HTML pages, CSS, ES-module JavaScript (no framework), Chart.js vendored
sample_app/          ShopStack demo services with chaos switches and recovery endpoints
infrastructure/      docker-compose.yml, prometheus.yml, Grafana dashboards
sample_data/         runbooks and past incidents
alembic/  scripts/  docs/
```

## License

MIT. See [LICENSE](LICENSE).
