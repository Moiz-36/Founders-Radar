# Founder's Radar

**Live:** [founders-radar-mmoizmaredia-7856.vercel.app](https://founders-radar-mmoizmaredia-7856.vercel.app). Click **Try the demo** to look around a sample company without signing up.

A market-intelligence platform that tracks a company's competitors — pricing, features, hiring, press, review-site ratings, and community buying-intent chatter — and turns detected changes into a designed report, on a schedule, per company.

## Why this exists

This started as a small, single-company pipeline built as a personalized, unsolicited demo — a way to show real technical and product judgment on a real problem, not a from-scratch attempt to out-build the commercial competitive-intelligence tools that already exist in this space.

After that first version worked end-to-end against real data, it was rebuilt into a real multi-tenant product: any signed-in user can track their own set of companies, with AI-assisted (human-reviewed) competitor/source discovery instead of hand-curated data. See `docs/09-v2-plan.md` for the pivot's plan and `docs/decisions.md` for the full build log. It's still a solo-built portfolio project, not a company — code quality, README clarity, and commit hygiene matter for the same reason as before.

## How it works

```
Discovery (LLM + web search) → Collectors → Change Detector → Analyst (RAG + LLM) → Validator → Scorer → Report (web, PDF on demand)
```

1. **Discovery** (per tracked company): an LLM + Tavily web search propose competitors and their pricing/feature/jobs/review/news/community source URLs; the user reviews and edits before anything is saved — never fully autonomous.
2. **Collectors** fetch each competitor's pricing page, feature/changelog page, job board, review-site profile (G2/Capterra/Trustpilot), recent press mentions, and community buying-intent chatter (HN — "alternative to X", "switching from X"), hashing content to detect any change at all.
3. **Change detector** runs a noise-aware word diff (ignoring whitespace, punctuation, filler words, copyright years) so cosmetic edits never reach the LLM, and hands the changed regions to the analyst. Measured against a hand-labeled eval set in [`/eval`](./eval). (It used to compare embeddings — that silently missed every change past the first ~200 words of a page; see `docs/03-change-detection.md`.)
4. **Analyst** retrieves related historical context via pgvector similarity search and prompts an LLM to explain what changed, why it matters to a competing founder, and how significant it is — insignificant changes are dropped.
5. **Validator** checks the analyst's claim is grounded in the actual content (every number must appear there, and most key words) to catch hallucination — flagged failures are logged, not silently dropped.
6. **Scorer** assigns High/Medium/Low priority from a small, explicit rubric (`backend/scoring/scorer.py`): a base level per source type, adjusted by the analyst's significance rating.
7. **Report assembler** turns the period's new signals into a web report — headline, executive summary, signal cards (each with a raw old-vs-new diff alongside the LLM summary), charts — with a designed PDF rendered on demand. A run with nothing new makes no report. The report's owner controls who can see it (private, invited by email, or public).

Runs per company on that company's own configurable interval (Cloud Scheduler → Cloud Run), not one shared weekly cron.

Around the pipeline:
- **Chat** about a company or a report, answered from its collected data. Each person's chat history is private to them.
- **Market data:** competitors' plan prices and funding rounds, with stock charts for public companies.
- **Demo mode:** one shared, read-only demo account filled with invented companies (`python -m backend.db.demo_seed <email>`). "Try the demo" signs visitors into it without a password; database policies refuse every write it attempts.
- **Limits and audit log:** each user can start a limited number of paid actions (runs, discovery, lookups) per hour, and runs, sharing and deletions are recorded in `audit_events`, which users can read but not change.

## Stack

FastAPI · PostgreSQL + pgvector (Supabase, with Row Level Security enforcing per-owner access) · SQLAlchemy · BeautifulSoup / Playwright · local sentence-transformers embeddings (free, no API key) · Groq (analyst + discovery) · Tavily (discovery web search) · matplotlib · Playwright/Chromium (PDF rendering) · Next.js + Supabase Auth (email/password, Google, GitHub) · Google Cloud Run + Cloud Scheduler

The pipeline (discovery/scraping/detection/analysis/rendering) is fully decoupled from the frontend, which reads/writes Supabase directly (via RLS-scoped queries, or the backend's `/discover`/`/run` endpoints for pipeline-triggering actions) — it never runs scraping or generation itself.

## Repo layout

```
backend/        # Python backend — discovery, collectors, detection, analysis, scoring, report assembly/rendering
eval/           # labeled change-detection eval set + precision runner
tests/          # pytest suite — pipeline, API, and RLS policies against a throwaway local Postgres
frontend/       # Next.js app — auth, dashboard, company management, custom widget dashboard, report viewer/sharing
infra/          # Cloud Run + Cloud Scheduler config, Dockerfile, SQL schema
```

## Running it locally

```bash
# Backend (requires Python 3.12 — 3.14 is too new, several deps have no wheels for it yet)
py -3.12 -m venv .venv
./.venv/Scripts/pip install -r backend/requirements.txt
./.venv/Scripts/python -m playwright install chromium
cp .env.example .env   # fill in DATABASE_URL, GROQ_API_KEY, TAVILY_API_KEY
./.venv/Scripts/uvicorn backend.main:app --reload

# Database — schema.sql is cumulative/append-only, safe to run once against a fresh
# Supabase project; against an already-provisioned one, apply only the new block(s).
psql "$DATABASE_URL" -f infra/sql/schema.sql

# Eval
./.venv/Scripts/python -m eval.run_eval

# Tests — start their own local Postgres + pgvector (pgserver, no Docker), never touch the
# real database, and block all outbound network calls
./.venv/Scripts/pip install -r requirements-dev.txt
./.venv/Scripts/python -m pytest

# Frontend
cd frontend
npm install
cp .env.local.example .env.local
npm run dev

# End-to-end tests (Playwright). Needs Docker for a local Supabase. Each run wipes and rebuilds
# that local database from infra/sql/schema.sql, then starts the backend, the frontend and a
# fake AI/search server (frontend/e2e/fake_upstream.py), so no real Groq or Tavily call is made.
npx supabase start -x studio,imgproxy,edge-runtime,logflare,vector,supavisor,storage-api,realtime,postgres-meta   # repo root, once
cd frontend
npx playwright install chromium   # once
npm run e2e          # all tests
npm run e2e:smoke    # the quick @smoke subset
```

No OpenAI account needed — embeddings run locally via `sentence-transformers` at zero cost.

## Deploying

In this order, because each part expects the one before it:

1. **Database:** run the new block(s) at the end of `infra/sql/schema.sql` in the Supabase SQL editor. The backend's `/health` answers 503 while the schema is behind.
2. **Frontend:** merge into `main`; Vercel deploys it.
3. **Backend:** build and deploy both Cloud Run services, from the **repo root** (the Dockerfiles need `backend/` in the build context). Deploy only after the build succeeds, or the old image is simply redeployed:
   ```bash
   gcloud builds submit --project=<project> --config=infra/api/cloudbuild.yaml --substitutions=_IMAGE=<region>-docker.pkg.dev/<project>/founders-radar/founders-radar-api .
   gcloud run deploy founders-radar-api --project=<project> --region=<region> --image=<region>-docker.pkg.dev/<project>/founders-radar/founders-radar-api
   ```
   The same two commands with `infra/cloud_function/cloudbuild.yaml` and `founders-radar-pipeline` deploy the scheduled service. Deploying with only `--image` keeps each service's existing secrets and settings.
4. **Scheduler:** the daily job needs a 30-minute attempt deadline (see `infra/scheduler_config.yaml`).

## Status

Fully live: frontend on Vercel, backend split across two GCP Cloud Run services — a public one (`founders-radar-api`) serving discovery/chat/on-demand runs for the frontend, and a private one on a daily Cloud Scheduler trigger for per-company scheduled reports. Both the original pipeline and the v2 multi-tenant product have been verified against real data and real accounts, not synthetic fixtures — see `docs/decisions.md` for the full dated trail, including every real bug found along the way (scraping edge cases, a Cloudflare-protected page, a Supabase RLS gap that made reports/signals world-readable, and — caught only once the interactive backend was actually deployed publicly for the first time — two production secrets with a corrupting trailing newline).

Tests: a pytest suite for the backend, database rules and API, Vitest for the frontend, and Playwright end-to-end tests that drive the real app in a browser.

Open items:
- The first "Try the demo" click after the backend has been idle can time out while the backend starts up.
- Grow `/eval` with real labeled snapshot pairs as they accumulate (it's currently 13 hand-written examples).
- Email notifications on new reports (Phase 3 of the v2 plan) — provider not yet chosen.

See [`docs/09-v2-plan.md`](./docs/09-v2-plan.md) for the current plan/status and [`docs/decisions.md`](./docs/decisions.md) for every non-obvious choice made along the way. [`docs/00-overview.md`](./docs/00-overview.md) still describes the original v1 pipeline build plan, which v2 builds on top of rather than replaces.
