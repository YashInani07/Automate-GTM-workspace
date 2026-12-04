# Changelog: v1.1 cleanup

## Bugs fixed
- **Website normalizer crashed on every page**: `soup.find("meta", name=...)` collides with BeautifulSoup's tag-name argument.
- **Creating/updating a sequence failed** (MissingGreenlet): responses lazy-loaded `steps` outside the async context.
- **Reply detector**: missing `selectinload` import broke the subject-match fallback; fetching with `RFC822` marked the user's inbox as read (now `BODY.PEEK`, read-only).
- **`POST /messages/{id}/send`** used `async with get_db()` (an async generator), so it always errored.
- **Follow-ups lost citations**: the merged multi-source profile was never saved, and enrichments were read in arbitrary order.
- **"Send via Gmail" re-ran the whole pipeline** and sent a different email than the one reviewed. New `POST /companies/{id}/send-draft` sends the exact draft.
- **Duplicate sends**: long Celery ETA tasks get re-delivered by Redis after its visibility timeout, and the sweeper could double-dispatch. Now scheduling is DB-driven and sends claim their message atomically.
- Rate limiter was configured but never applied; it now guards `/enrich`.

## Architecture
- Pipeline moved from FastAPI `BackgroundTasks` to a **Celery task** (survives restarts, runs off the web process).
- Migrated from the end-of-life `google-generativeai` SDK to **`google-genai`** (native async; no thread offload).
- Pinned FastAPI `<0.120`: the newest release crashes on requests with the OpenTelemetry API it pulls in.

## Cleanup
- Removed duplicated logic: enrollment cancel (4 copies), LLM call/parse (3), webhook POST (2), normalizer link/email/industry parsing (2).
- Removed hardcoded brand colors, `/workspace` paths, Render-specific DB hostname hacks, unused deps (`grpcio`, `redis` pin), legacy pip resolver flag.
- Pydantic v1 `class Config` → `ConfigDict`; CORS credentials disabled with wildcard origins; Docker runs as non-root.

## Added
- 19 unit tests (normalizers, URL handling, LLM parsing, pipeline helpers, reply parsing, app wiring).
- Verified end-to-end against real Postgres + Redis + Celery: pipeline → enroll → send → follow-up → reply stop, concurrent-send race, pause/resume, rate limit.
