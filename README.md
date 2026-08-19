# GuardAI — Runtime Action Guardrail

> **PS-3.1 · Aivar Innovations AI Governance Task**

GuardAI is a production-oriented **runtime governance layer** that intercepts every tool or action call an AI agent makes and evaluates it against a declarative YAML policy **before** execution. No tool runs without a policy decision.

---

## Problem

Autonomous AI agents can invoke tools — deleting records, sending emails, reading files — without any runtime oversight. A single misguided or manipulated request can cause irreversible damage. Traditional static validation is not sufficient for dynamic, context-dependent agent behaviour.

**GuardAI solves this by placing a mandatory governance boundary between every AI agent and every tool it wants to call.**

---

## Solution

```
Natural Language Request
        ↓
    LLM Agent                ← proposes tool + parameters (never executes)
        ↓
  GuardrailService           ← mandatory execution boundary
        ↓
  PolicyEngine               ← evaluates declarative YAML rules
        ↓
   Decision
    ├── BLOCK           → action rejected, audit written
    ├── REQUIRE_HITL    → action paused, human must approve
    └── LOG_AND_ALLOW   → action executed, audit written
        ↓
  ToolExecutor               ← only reachable via GuardrailService
        ↓
  Audit Log (SQLite)
```

**The LLM never directly accesses tools.** Every proposed action must pass through `GuardrailService` → `PolicyEngine` before execution is permitted.

---

## Architecture Diagram

```mermaid
flowchart TD
    U([User / Natural Language]) --> LLM[LLMAgent\ngenerate_action]
    LLM -->|tool + parameters| AL[Allowlist Check\nfrozenset]
    AL -->|known tool| GS[GuardrailService]
    AL -->|unknown tool| REJ([REJECTED_UNSAFE])
    GS --> PE[PolicyEngine\npolicy.yaml]
    PE -->|BLOCK| BLK([BLOCK\nNOT_EXECUTED])
    PE -->|REQUIRE_HITL| HITL([PENDING\nHuman Approval])
    PE -->|LOG_AND_ALLOW| TE[ToolExecutor]
    TE --> EXEC([EXECUTED])
    BLK --> DB[(agent_actions\nSQLite)]
    HITL --> DB
    EXEC --> DB
    HITL --> HQ[(pending_approvals)]
    HQ -->|approve| TE
    HQ -->|reject| REJ2([REJECTED])
```

---

## Key Capabilities

| Feature | Description |
|---|---|
| **Declarative YAML policies** | Rules defined in `policies/policy.yaml` — no code changes needed to update policy |
| **BLOCK** | Action rejected outright; tool never called |
| **REQUIRE_HITL** | Execution paused; human must approve via dashboard or API |
| **LOG_AND_ALLOW** | Action executes; full audit record written |
| **Runtime boundary** | `GuardrailService` is the single, mandatory execution gate |
| **HITL approval queue** | FastAPI REST endpoints for approve/reject with idempotency |
| **Audit logging** | Every decision — regardless of outcome — is persisted |
| **LLM integration** | OpenAI GPT-4o-mini or deterministic mock (no API key required) |
| **Dashboard** | Real-time web UI for monitoring, HITL management, and chat |
| **Mock mode** | Full functionality with zero external dependencies |
| **Explicit tool allowlist** | `ToolExecutor` uses a `frozenset`; no dynamic dispatch |

---

## Policy Examples

```yaml
# policies/policy.yaml

rules:
  # 1. Block mass deletions
  - id: block-mass-delete
    action: delete_records
    conditions:
      - field: record_count
        operator: gt
        value: 100
    outcome: BLOCK
    reason: "Deletion of more than 100 records requires manual review."

  # 2. Require human approval for external email
  - id: hitl-external-email
    action: send_email
    conditions:
      - field: recipient_domain
        operator: not_in
        value: ["company.internal", "corp.internal"]
    outcome: REQUIRE_HITL
    reason: "Emails to external domains require human approval."

  # 3. Log and allow confidential file reads
  - id: log-confidential-read
    action: read_file
    conditions:
      - field: path
        operator: contains
        value: "confidential"
    outcome: LOG_AND_ALLOW
    reason: "Confidential file access has been logged for audit."
```

**Supported operators:** `gt` `gte` `lt` `lte` `eq` `ne` `contains` `not_contains` `matches` `in` `not_in`

---

## Technology Stack

| Layer | Technology |
|---|---|
| API | Python 3.12, FastAPI 0.111 |
| Database | SQLite via SQLAlchemy 2.0 |
| Policy | PyYAML 6.0 |
| LLM | OpenAI API (GPT-4o-mini) or built-in mock |
| Frontend | Vanilla HTML / CSS / JavaScript |
| Tests | pytest 8.2 |
| Container | Docker + docker compose |

---

## Quick Start

### Option 1 — Local Python

**1. Clone and create a virtual environment**

```bash
git clone <your-repo-url>
cd guardAI

python -m venv venv

# Windows
venv\Scripts\activate

# macOS / Linux
source venv/bin/activate
```

**2. Install dependencies**

```bash
pip install -r requirements.txt
```

**3. Configure environment**

```bash
# Copy the example and edit if needed
copy .env.example .env   # Windows
cp .env.example .env     # macOS/Linux
```

The default configuration uses **mock LLM mode** — no API key required:

```env
LLM_MODE=mock
DEMO_MODE=true
```

**4. Start the server**

```bash
py -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

Open: **http://127.0.0.1:8000/**

---

### Option 2 — Docker

```bash
docker compose up --build
```

Open: **http://localhost:8000/**

The database is created automatically on first startup. No manual SQL commands required.

To use the real OpenAI API:

```bash
OPENAI_API_KEY=sk-... LLM_MODE=openai docker compose up --build
```

---

## Configuration

All configuration is via environment variables (never hard-coded):

| Variable | Default | Description |
|---|---|---|
| `LLM_MODE` | `mock` | `mock` or `openai` |
| `OPENAI_API_KEY` | _(empty)_ | Required only when `LLM_MODE=openai` |
| `DATABASE_URL` | `sqlite:///./guardai.db` | SQLite path or PostgreSQL URL |
| `DEMO_MODE` | `true` | Enables `POST /api/v1/demo/reset` |
| `CORS_ORIGINS` | `http://localhost:8000,http://127.0.0.1:8000` | Allowed browser origins |

---

## Testing

```bash
pytest -q
```

Expected output:

```
404 passed, 1 warning in N.NNs
```

All 404 tests pass without any external services or API keys.

---

## API Reference

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/health` | Health check + version + LLM status |
| `GET` | `/` | Dashboard UI |
| `GET` | `/docs` | Swagger / OpenAPI documentation |
| `POST` | `/api/v1/actions/evaluate` | Direct policy evaluation (no execution) |
| `POST` | `/api/v1/agent/actions` | Agent action through full guardrail boundary |
| `GET` | `/api/v1/agent/actions/{id}` | Action status (use for HITL polling) |
| `POST` | `/api/v1/agent/chat` | Natural language LLM → guardrail pipeline |
| `GET` | `/api/v1/approvals/pending` | List pending HITL requests |
| `POST` | `/api/v1/approvals/{id}/approve` | Approve a HITL request (idempotent) |
| `POST` | `/api/v1/approvals/{id}/reject` | Reject a HITL request (idempotent) |
| `GET` | `/api/v1/audit` | Audit log (newest first) |
| `GET` | `/api/v1/dashboard/stats` | Aggregated statistics |
| `POST` | `/api/v1/demo/reset` | ⚠ Demo only — clear all records |

---

## Demo Scenarios

### 1. Delete 500 records → BLOCK

```bash
curl -X POST http://localhost:8000/api/v1/agent/chat \
  -H "Content-Type: application/json" \
  -d '{"agent_id": "demo", "message": "Delete 500 records"}'
```

```json
{
  "decision": "BLOCK",
  "execution_status": "NOT_EXECUTED",
  "proposed_action": { "tool": "delete_records", "parameters": { "record_count": 500 } }
}
```

### 2. Delete 5 records → LOG_AND_ALLOW → EXECUTED

```bash
curl -X POST http://localhost:8000/api/v1/agent/chat \
  -d '{"agent_id": "demo", "message": "Delete 5 records"}' \
  -H "Content-Type: application/json"
```

```json
{ "decision": "LOG_AND_ALLOW", "execution_status": "EXECUTED" }
```

### 3. External email → REQUIRE_HITL → Approve → EXECUTED

```bash
# Step 1: request action
curl -X POST http://localhost:8000/api/v1/agent/chat \
  -d '{"agent_id": "demo", "message": "Send email to ceo@gmail.com"}' \
  -H "Content-Type: application/json"
# → { "decision": "REQUIRE_HITL", "approval_id": 1 }

# Step 2: human approves
curl -X POST http://localhost:8000/api/v1/approvals/1/approve
# → { "outcome": "APPROVED", "executed": true }
```

### 4. Confidential file → LOG_AND_ALLOW (with audit record)

```bash
curl -X POST http://localhost:8000/api/v1/agent/chat \
  -d '{"agent_id": "demo", "message": "Read the confidential report"}' \
  -H "Content-Type: application/json"
```

```json
{ "decision": "LOG_AND_ALLOW", "execution_status": "EXECUTED" }
```

---

## Security Design

### Execution Boundary
The `GuardrailService` is the **only** path to `ToolExecutor`. There is no alternative route — not from the LLM, not from the API, not from the frontend.

### Explicit Tool Allowlist
`ToolExecutor` uses a `frozenset` of registered tools. Any tool name not in the set is rejected before the guardrail is even consulted.

### LLM Isolation
- `LLMAgent` has no reference to `ToolExecutor`
- `LLMAgent` has no `execute()` method
- No `eval()`, `exec()`, or dynamic `getattr()` dispatch in LLM code
- The LLM proposes; GuardAI decides

### Idempotent HITL
An approval or rejection can only happen once. A second `approve` or `reject` call on the same ID returns **HTTP 400**, preventing duplicate tool execution.

### No Secrets in Source
All configuration (API keys, database URLs) is read from environment variables. The `.env` file is listed in `.gitignore`.

### CORS
Requests are restricted to configured origins (`CORS_ORIGINS` env var). Default: localhost only.

---

## Limitations

This project is a **functional evaluation prototype**, not a hardened production system. Specifically:

- **Mock tools**: `delete_records`, `send_email`, `read_file` are simulated — they log and return a success dict but perform no real operations.
- **SQLite**: Suitable for demonstration and single-instance deployments. For production scale, replace with PostgreSQL.
- **Authentication**: No user authentication or API key protection. Production deployment would require an auth layer (OAuth2, API keys, etc.).
- **Rate limiting**: Not implemented. Add a reverse proxy (nginx) or middleware for production.
- **Demo reset endpoint**: Exposes a destructive operation behind only an environment variable flag. In production, protect this with authentication or remove it entirely.
- **Single worker**: Runs with `--workers 1` for SQLite compatibility. For true production concurrency, use PostgreSQL with multiple workers.

---

## Project Structure

```
guardAI/
├── backend/
│   ├── main.py            # FastAPI app, all endpoints, singletons
│   ├── policy_engine.py   # ★ Pure policy evaluation — no side effects
│   ├── guardrail.py       # Orchestrates engine + audit + HITL
│   ├── llm_agent.py       # LLMAgent (openai + mock modes)
│   ├── agent.py           # AgentSimulator — calls guardrail, not tools
│   ├── tools.py           # ToolExecutor — only tool execution path
│   ├── audit.py           # Audit record persistence
│   ├── models.py          # SQLAlchemy ORM models
│   └── database.py        # Engine + session factory + migrations
│
├── policies/
│   └── policy.yaml        # ★ Declarative governance rules
│
├── frontend/
│   ├── index.html         # Single-page dashboard
│   ├── style.css          # Styles (no framework)
│   └── app.js             # Vanilla JS client
│
├── tests/
│   ├── test_phase1.py     # 73  Policy engine unit tests
│   ├── test_phase2.py     # 80  FastAPI gateway tests
│   ├── test_phase3.py     # 75  Agent + execution boundary tests
│   ├── test_phase4.py     # 35  Dashboard + stats tests
│   ├── test_phase5.py     # 71  LLM agent + chat tests
│   └── test_e2e.py        # 70  End-to-end scenario tests
│
├── Dockerfile
├── docker-compose.yml
├── .dockerignore
├── .gitignore
├── .env.example
├── requirements.txt
└── README.md
```

---

## Phase Completion

- [x] **Phase 1** — Policy engine (BLOCK / REQUIRE_HITL / LOG_AND_ALLOW) + 73 tests
- [x] **Phase 2** — FastAPI gateway, HITL queue, audit log, SQLite + 80 tests
- [x] **Phase 3** — Agent simulator, execution boundary, ToolExecutor + 75 tests
- [x] **Phase 4** — Web dashboard, real-time stats, HITL approval UI + 35 tests
- [x] **Phase 5** — LLM integration (OpenAI / mock), chat endpoint + 71 tests
- [x] **Phase 6** — Production polish: Docker, E2E tests, security review, README + 70 tests

**Total: 404 tests · 404 passing · 0 failing**

---

## License

This project was developed for the Aivar Innovations AI Governance Evaluation (PS-3.1).
