# GTM Automated Workflow Engine

**Live:** https://gtm-web-86hu.onrender.com · **API docs:** `/docs`

An async backend that automates B2B sales research and outreach. Give it a company domain and it:

1. **Scrapes** the site plus any extra URLs (Jina Reader → Markdown, or raw HTML + BeautifulSoup)
2. **Normalizes** every source into one canonical company profile
3. **Analyzes** it with Gemini: summary, pain points, buying signals, outreach angle, each with **inline source citations**
4. **Drafts** a personalized cold email grounded in those sources
5. **Syncs** to Zapier / any CRM via webhooks
6. **Runs a multi-step follow-up sequence** and **stops automatically when the prospect replies** (IMAP thread matching)

## Architecture

```
Browser UI ──► FastAPI (async REST, /api/v1) ──► PostgreSQL (SQLAlchemy async + Alembic)
                     │ 202 Accepted
                     ▼
                Redis broker ──► Celery worker ──► Connector → Normalizer → Gemini → SMTP / CRM webhook
                                     ▲
                                Celery beat: dispatch due follow-ups (1 min) · poll inbox for replies (5 min)
```

| Layer | Tech |
|---|---|
| API | FastAPI, Pydantic v2, slowapi (rate limiting) |
| Data | PostgreSQL (JSONB), SQLAlchemy 2.0 async + asyncpg, Alembic |
| Jobs | Celery + Redis, Celery beat |
| AI | Google Gemini via `google-genai` (native async, JSON mode) |
| Scraping | httpx, BeautifulSoup, Jina Reader API, tenacity retries |
| Email | aiosmtplib (send), IMAP (reply detection) |
| Deploy | Docker, docker-compose, Render (`render.yaml`) + Neon Postgres |

### Key design decisions
- **Plugin registries.** Connectors and CRMs implement an abstract base class and are auto-discovered (`importlib` + `inspect`). A new data source is one new file.
- **DB-driven scheduling.** Follow-ups are rows with `scheduled_at`; a beat sweeper dispatches due rows. There are no long Celery ETA tasks, because the Redis broker re-delivers those after its visibility timeout and would duplicate multi-day follow-ups.
- **Idempotent sends.** Each send first runs `UPDATE … WHERE status IN (eligible) RETURNING id`. Duplicate or late tasks no-op, so cancelling or pausing is just a status change.
- **Grounded generation.** Sources are labelled `[Source #n]` and the model must cite them, which keeps emails factual and reviewable.
- **Human in the loop.** Default is `draft_only`; per-step `auto_send=false` holds follow-ups for approval.
- **Full audit trail.** Every pipeline stage writes to `audit_history`; the UI streams it live.

## Project layout
```
app/
  api/v1/endpoints/   REST routes (companies, enrichment, sources, sequences, analytics, health)
  connectors/         scrapers (jina, website) + auto-discovering registry
  normalizers/        raw payload → canonical profile
  crm/                CRM adapters (webhook) + registry
  services/           pipeline, llm, sequence_engine, reply_detector, email
  worker/             Celery app, beat schedule, tasks
  models/ schemas/ crud/   ORM models, Pydantic schemas, DB access
alembic/              migrations
tests/                unit tests (no external services needed)
```

## Run locally

1. Create your env file:
   ```bash
   cp .env.example .env   # then set GEMINI_API_KEY and JINA_API_KEY
   ```
2. Start everything (Postgres, Redis, migrations, API, worker, beat):
   ```bash
   docker compose up --build
   ```
3. Open the UI and API docs:
   ```bash
   open http://localhost:8500        # UI
   open http://localhost:8500/docs   # Swagger
   ```

## Run tests
1. Install dev dependencies:
   ```bash
   pip install -r requirements-dev.txt
   ```
2. Run the suite:
   ```bash
   pytest -q
   ```

## Main endpoints
| Method | Path | Purpose |
|---|---|---|
| POST | `/api/v1/companies` | Add a company |
| POST | `/api/v1/companies/{id}/enrich?connector=jina` | Queue the full pipeline (rate-limited) |
| GET | `/api/v1/companies/{id}/audit` | Live pipeline log |
| GET | `/api/v1/companies/{id}/results` | Latest analysis + email draft |
| POST | `/api/v1/companies/{id}/send-draft` | Send the reviewed draft as-is |
| POST | `/api/v1/sequences` | Create a multi-step sequence |
| POST | `/api/v1/companies/{id}/enroll` | Enroll a company in a sequence |
| POST | `/api/v1/enrollments/{id}/pause` · `/resume` · `/cancel` | Control an enrollment |
| POST | `/api/v1/messages/{id}/send` | Approve and send a drafted step |

## Configuration
See `.env.example`. Required: `DATABASE_URL`, `GEMINI_API_KEY`, `JINA_API_KEY`. SMTP/IMAP, Zapier and CRM webhooks are optional; each feature is skipped (and audited as skipped) when it isn't configured.
