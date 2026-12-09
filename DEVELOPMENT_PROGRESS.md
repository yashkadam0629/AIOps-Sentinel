# Development progress

All 10 phases are complete. Version 1.0.0.

| # | Phase | Status | Exit check |
| --- | --- | --- | --- |
| 1 | Architecture and planning | Done | Architecture document approved |
| 2 | Project setup | Done | Migrations, server start and health check work on PostgreSQL 16 |
| 3 | Agents, synthetic simulator, remediation core | Done | Each agent unit-tested; correct cause found in 10/10 scenarios at P1 and P3 |
| 4 | RAG and incident memory | Done | Ingestion, retrieval and memory tests pass; sample knowledge seeds into Postgres and Chroma |
| 5 | LangGraph orchestration and persistence | Done | All 10 scenarios resolve end to end; an approval survives a simulated restart |
| 6 | ShopStack, live telemetry, scheduler | Done | ShopStack run as real processes (chaos switches, recovery endpoints, JSON logs → Log agent); scheduler test passes |
| 7 | API, auth, approvals, WebSockets | Done | Full API flow from simulation to PDF; roles, uploads, admin and audit trail tested |
| 8 | Frontend (11 pages) | Done | Real headless-Chrome run: login, simulate, approve, resolve and every page load with no console errors |
| 9 | Advanced features and integration | Done | Replay and correlation tested; 124 tests pass |
| 10 | Documentation | Done | README with Windows commands, plus architecture, API and demo docs, with screenshots |

## How it was verified

- `pytest` runs 124 tests: unit tests for agents, LLM layer, RAG, remediation safety, graph routing and live adapters, plus integration tests against PostgreSQL for workflow, API, scheduler and knowledge.
- The frontend was exercised in headless Chrome with Playwright. Screenshots are in `docs/screenshots/`.
- ShopStack was run as four real processes on a local PostgreSQL. The pool leak, config error and CPU burn faults were injected and fixed through the backend's `LiveInfraBackend`.

## Known limitations

- **Docker Compose was never run in the build environment**, which had no Docker daemon. The compose file passes `docker compose config`, the Postgres init script was run against a real Postgres, and the ShopStack app was run outside Docker. Your first `docker compose up --build` on Windows is the first full container run.
- **Prometheus was never run in the build environment either.** The PromQL queries are tested with mocked Prometheus responses only. If the dashboard stays in synthetic mode with ShopStack up, check http://localhost:9090/targets.
- **Live "scaling"** changes a service's request concurrency (`/admin/workers`), because Compose can't change replica counts of a named container at runtime. The UI and docs say so.
- **Replay** works only for incidents produced by the synthetic simulator. Raw live telemetry isn't stored at full fidelity. Replay threads are in-memory and are not resumed after a restart.
- **The ONNX embedding model** downloads on first use (about 80 MB). Offline, set `EMBEDDING_PROVIDER=hash` and run `python scripts/reindex.py`.
- **LLM prices** in `backend/rules/pricing.yaml` ship empty, so cost shows as "not priced" until you add rates.
- **The single-process design** (one Uvicorn worker, in-process event bus) is intentional for a local demo. Scaling out would need Redis for the event bus.

## Possible next steps

- Run the full Docker stack on Windows and tune detection thresholds for real ShopStack traffic.
- Add a Playwright UI test to CI. The ad-hoc script used during development covered the main flow.
- Add OpenTelemetry tracing as a third evidence source next to metrics and logs.
