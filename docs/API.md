# API reference

The interactive OpenAPI documentation is at **http://127.0.0.1:8000/docs**. Use its **Authorize** button with a demo user.

Every `/api` route except login and health needs `Authorization: Bearer <token>`. Errors always have this shape:

```json
{"error": {"code": "forbidden", "message": "Requires the 'approver' role or higher", "details": {}}}
```

## Authentication

| Method | Path | Role | Purpose |
| --- | --- | --- | --- |
| POST | `/api/auth/login` | public | Form fields `username`, `password`; returns `access_token`. Limited to 5 per minute. |
| GET | `/api/auth/me` | any | Current user |

## Incidents

| Method | Path | Role | Purpose |
| --- | --- | --- | --- |
| GET | `/api/incidents` | viewer | Filters: `status` (repeatable), `active`, `severity`, `service`, `q`. Also `sort` (`detected_at`, `severity`, `priority`, `status`, `code`), `order`, `page`, `page_size` |
| GET | `/api/incidents/search?q=` | viewer | Natural-language similarity search over incident memory |
| POST | `/api/incidents/simulate` | operator | Same as `/api/simulation/simulate` |
| GET | `/api/incidents/{id}` | viewer | Full detail: alerts, analysis rounds, actions, approvals, live workflow state, simulation check, dependency impact, recent deployments |
| GET | `/api/incidents/{id}/timeline?since=` | viewer | Ordered events (`seq`) |
| GET | `/api/incidents/{id}/agents` | viewer | Agent executions with outputs |
| GET | `/api/incidents/{id}/evidence` | viewer | Evidence items |
| POST | `/api/incidents/{id}/approve` · `/reject` | operator* | Decide the pending approval. Body `{"comment": "..."}` |
| POST | `/api/incidents/{id}/replay` | operator | Replay a closed simulated incident |
| GET | `/api/incidents/{id}/report` | viewer | Report JSON |

\* High-risk actions need the approver role. The server checks the role required by each request.

## Simulation

| Method | Path | Role | Purpose |
| --- | --- | --- | --- |
| GET | `/api/simulation/scenarios` | viewer | The 10 scenarios |
| POST | `/api/simulation/simulate` | operator | Body: `scenario`, `severity` (P1–P4), `mode` (`synthetic`, `live` or `auto`) |
| POST | `/api/simulation/reset` | operator | Clear faults (and live chaos switches) |
| GET | `/api/simulation/status` | viewer | Active faults, versions, whether live mode is available |

## Approvals

| Method | Path | Role | Purpose |
| --- | --- | --- | --- |
| GET | `/api/approvals?status=pending\|approved\|rejected\|all` | viewer | Requests with incident, action, risks and evidence |
| POST | `/api/approvals/{id}/approve` · `/reject` | operator* | Decide a request |

## Monitoring

| Method | Path | Role | Purpose |
| --- | --- | --- | --- |
| GET | `/api/monitoring/metrics?service=&metric=&minutes=` | viewer | Time series from the active telemetry |
| GET | `/api/monitoring/services` | viewer | Health and current metrics per service, plus availability |
| GET | `/api/monitoring/dependencies?service=` | viewer | Dependency graph and blast radius |
| GET | `/api/monitoring/risks` | viewer | Latest predictive risk estimates |
| GET | `/api/monitoring/mode` | viewer | Active mode (`live` or `synthetic`) and scheduler status |

## Agents, reports, knowledge, analytics, admin

| Method | Path | Role |
| --- | --- | --- |
| GET | `/api/agents/status`, `/api/graph/mermaid` | viewer |
| GET | `/api/reports`, `/api/reports/{id}`, `/{id}/html`, `/{id}/pdf`, `/{id}/export` | viewer |
| POST | `/api/knowledge/upload` (multipart: `file`, `doc_type`, `title`) | operator |
| GET | `/api/knowledge/documents`, `/api/knowledge/search?q=&scope=all\|documents\|incidents` | viewer |
| DELETE | `/api/knowledge/documents/{id}` | admin |
| GET / POST | `/api/knowledge/runbooks`, `/runbooks/generate/{incident_id}` | viewer / operator |
| POST | `/api/knowledge/runbooks/{id}/approve\|reject` | approver |
| GET | `/api/analytics/overview\|trends\|agents\|causes\|services\|remediation\|llm-usage\|severity` | viewer |
| GET / POST / PATCH | `/api/admin/users` | admin |
| GET | `/api/admin/policy`, `/api/admin/audit` | approver |
| GET | `/api/health`, `/metrics` | public |

## WebSockets

- `/ws/activity` carries all events.
- `/ws/incidents/{id}?since=<seq>` carries one incident's events, replaying any missed after `seq`.

The first message must be `{"token": "<JWT>"}`. Messages arrive as:

```json
{"type": "event", "incident_id": "...", "event_type": "agent_completed", "agent": "root_cause",
 "status": "completed", "summary": "...", "seq": 12, "ts": "..."}
```
