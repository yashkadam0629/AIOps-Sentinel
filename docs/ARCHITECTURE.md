# Architecture

## Components

| Layer | Modules | Notes |
| --- | --- | --- |
| Frontend | `frontend/` | 11 static pages served by FastAPI from the same origin. Safe DOM helpers mean API text is never injected as HTML. Live updates arrive over WebSocket. |
| API | `backend/api/` | FastAPI routers with JWT (OAuth2 password flow), role dependencies, slowapi rate limits, the shared error shape `{error:{code,message,details}}` and OpenAPI at `/docs`. |
| Orchestration | `backend/orchestration/` | A LangGraph `StateGraph` (14 nodes) with an `AsyncPostgresSaver`. The workflow manager runs threads in the background, resumes them after interrupts and recovers them at startup. |
| Agents | `backend/agents/` | Eight agents sharing `BaseAgent`, which adds a timeout, retries, events, execution records and metrics. |
| Telemetry | `backend/sources/` | Interfaces (`MetricsSource`, `LogSource`, `DeploymentSource`, `InfraBackend`) with live, synthetic and replay implementations. |
| Knowledge | `backend/rag/`, `backend/memory/` | ChromaDB collections `knowledge` and `incident_memory`, loaders and splitters, embeddings, a retriever and incident memory. |
| Safety | `backend/remediation/`, `backend/security/action_policy.py` | Allow-listed actions, a policy engine, an executor with audit trail, a verifier and read-only diagnostics. |
| Persistence | `backend/models/`, `alembic/` | 21 tables (SQLAlchemy 2 async) plus LangGraph's checkpoint tables. |
| Background | `backend/scheduler.py` | Monitoring loop, metric history and predictive risk assessment. |

## Evidence model and confidence

Agents exchange `Evidence` objects. Each has a key, a kind (`metric`, `log`, `anomaly`, `diagnostic`, `historical`, `document` or `deployment`), a source reference, its content, machine-readable *signals*, a weight and an `is_current` flag.

The Root Cause agent (`services/cause_catalog.py`) scores each cause:

```
support       = sum(signature weight x strongest evidence weight) over matching signals
contradiction = same, over signals that argue against the cause (local signals only count on the cause's own service)
confidence    = 1 - exp(-(support - contradiction) / 1.6)
```

Four guards then apply:

- Confidence is capped at **0.60** unless the support comes from at least two kinds of evidence.
- It's capped at **0.30** when only generic or context signals support the cause (error rate, latency, "pool normal", and so on).
- Matching historical incidents add at most **+0.15**, and only on top of current evidence.
- A cause whose remediation already failed is multiplied by 0.3 during re-investigation.

The evidence gate requires confidence of at least **0.65** and a lead of at least **0.10** over the runner-up. Otherwise the workflow runs read-only diagnostics, up to two rounds, and then escalates.

## Remediation safety

1. Agents can only *name* an action ID from the registry (`remediation/actions.py`). Its parameters are validated by strict Pydantic models, and recovery scripts are a fixed `Literal` list. Nothing can build a shell command.
2. The policy engine (`security/action_policy.py`) enforces these rules:
    - Read-only actions run automatically.
    - High-risk actions **always** need an approver. This is enforced in code, not in configuration.
    - Low-risk actions run automatically only when `AUTO_REMEDIATE_LOW_RISK=true`, a rule in `rules/action_policy.yaml` matches, and the incident is not a P1 on a tier-1 service.
3. The executor applies a hard timeout and bounded retries, and writes an audit row before and after each attempt.
4. The approval manager writes the decision and its audit row to PostgreSQL *before* resuming the paused LangGraph thread.
5. The verifier requires every breached metric to be back within its recovery threshold for three consecutive samples, plus a passing health check. An action that "succeeded" but didn't restore the service leads to the next untried action, then one re-investigation with that cause excluded, then escalation.
6. Uploaded documents, retrieved text and logs are fenced as `<data>` in prompts and never change the action enum. Untrusted documents are excluded from retrieval.

## Simulation and ground truth

`simulation/scenario_generator.py` describes each fault: its metric effects over time, the log lines it causes, and which action removes it. `simulated_services.py` produces telemetry as pure functions of time and seed, with a virtual clock so verification doesn't wait in real time. Remediation actions change the environment's state.

The expected cause is written to `simulation_runs` and compared with the diagnosis when the workflow finishes. That comparison feeds the "Diagnosis accuracy" figure on the analytics page.

Live mode (`simulation/live_chaos.py`, `sample_app/`) flips real fault switches in the ShopStack containers. Prometheus, the JSON log files and Docker provide the same interfaces the agents use in synthetic mode.

## Persistence and recovery

- Every node's output is checkpointed under the thread ID, which is also the incident ID.
- `WorkflowManager.recover()` runs at startup. It re-attaches threads waiting for approval and resumes threads that crashed mid-step from their last checkpoint.
- The simulator's environment is saved to `data/simulation_state.json`, so simulated incidents also survive restarts.

## Advanced features

| Feature | Where |
| --- | --- |
| Prioritisation (severity, business impact, breadth, customer impact, duration) | `services/prioritization.py` |
| Incident correlation (merge alerts into an open incident on the same service) | `incident_service.find_open_duplicate`, `create_incident_node` |
| Deployment impact analysis | `RootCauseAgent._deployment_evidence`, incident detail `recent_deployments` |
| Runbook generation with human review | `services/runbook_service.py`, `/api/knowledge/runbooks` |
| Natural-language incident search | `/api/incidents/search`, `/api/knowledge/search` |
| Dependency mapping and blast radius | `simulation/topology.py`, `/api/monitoring/dependencies`, SVG map in the UI |
| Incident replay (simulated incidents, isolated environment) | `services/replay_service.py` |
| Multi-LLM | `llm/` (mock, Gemini, OpenAI, Anthropic, Ollama) |
| Explainable decisions (evidence, reasoning, confidence; no chain-of-thought) | `RootCauseOutput`, investigation page |
| Notifications (Slack webhook, email, always logged) | `services/notification_service.py` |
