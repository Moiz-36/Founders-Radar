"""FastAPI app entrypoint and pipeline orchestration.

Each stage (collect / detect / analyze / score / assemble) is called independently here so
the pipeline can also be driven from a script or the scheduled Cloud Run service without
going through HTTP at all.
"""

import hmac
import logging
import os
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone

import requests
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from openai import RateLimitError
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, or_, select, text, update

from backend.analysis.analyst import (
    analyze_change,
    retrieve_related_context,
    summarize_baseline,
)
from backend.analysis.validator import validate_signal
from backend.chat.qa import (
    ChatMessage,
    CompetitorSummary,
    SignalContext,
    SnapshotContext,
    build_company_system_prompt,
    build_report_system_prompt,
    stream_answer,
)
from backend.collectors import COLLECTOR_BY_SOURCE_TYPE
from backend.db.models import ChatMessage as ChatMessageRow
from backend.db.models import (
    Competitor,
    FundingRoundRow,
    PricePlanRow,
    Report,
    Signal,
    Snapshot,
    Source,
    TargetCompany,
)
from backend.db.schema_check import expected_schema, schema_problems
from backend.db.session import SessionLocal, engine
from backend.settings import env_int
from backend.detection.change_detector import detect_change, embed
from backend.discovery import find_competitors, find_sources
from backend.llm import wait_budget
from backend.market.funding import find_funding
from backend.market.pricing import extract_price_plans
from backend.market.stocks import fetch_price_history
from backend.report.assembler import assemble_report
from backend.report.pdf_renderer import render_report_pdf
from backend.scoring.scorer import score_signal

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("founders_radar.pipeline")

# Filled in at startup (see _lifespan): tables/columns the code uses that the live database
# lacks, i.e. infra/sql/schema.sql wasn't applied before this code was deployed.
_schema_problems: list[str] = []


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    global _schema_problems
    missing = missing_settings()
    if missing:
        logger.warning(
            "Missing settings in .env: %s. Features that need them will fail until they are set.",
            ", ".join(missing),
        )
    try:
        _schema_problems = schema_problems(engine, expected_schema())
    except Exception as e:  # noqa: BLE001 - a failed check must not stop the service starting
        _schema_problems = [f"could not check the database schema: {type(e).__name__}"]
    if _schema_problems:
        logger.warning(
            "Database is behind the code (apply infra/sql/schema.sql in Supabase): %s",
            "; ".join(_schema_problems),
        )
    yield


app = FastAPI(title="Founder's Radar Pipeline", lifespan=_lifespan)

# The routes below have no per-user auth of their own: the frontend's app/api/* routes check
# the caller's session and ownership (via RLS-scoped Supabase queries) before calling here.
# This service is public on Cloud Run, so PIPELINE_SHARED_SECRET makes sure only that
# frontend can call it — anyone else who finds the URL can't trigger Groq/Tavily calls or DB
# writes. Unset (the local-dev default), the check is a no-op.
PIPELINE_SHARED_SECRET = os.environ.get("PIPELINE_SHARED_SECRET")

# A running run writes run_heartbeat_at this often. One with no heartbeat for RUN_STALE_AFTER is
# assumed dead (its instance was shut down mid-run) and may be claimed again; a slow run that
# is still alive keeps beating and is never claimed twice (find.md #16/#17).
RUN_HEARTBEAT_INTERVAL_SECONDS = 60.0
RUN_STALE_AFTER = timedelta(minutes=5)
# The scheduled pass stops *starting* new companies after this long, so it answers within
# Cloud Scheduler's 30-minute attempt deadline (infra/scheduler_config.yaml); past it, the
# pass counts as failed and is retried while still running. Companies it didn't reach stay
# due and go first tomorrow (most overdue first).
SCHEDULED_TIME_BUDGET_SECONDS = env_int("PIPELINE_TIME_BUDGET_SECONDS", 1500)
# The scheduler fires at a fixed time, but a run's own timestamps land a little after it.
# Without slack, a 7-day company checked at 08:00:40 isn't due at 08:00:10 a week later and
# slips to day 8.
DUE_CHECK_GRACE = timedelta(hours=1)


@app.middleware("http")
async def require_shared_secret(request: Request, call_next):
    if request.url.path == "/health":
        return await call_next(request)
    if not PIPELINE_SHARED_SECRET:
        # Unset is only acceptable locally. On Cloud Run (which sets K_SERVICE) it would leave
        # the public URL open to anyone, so refuse everything until the secret is configured.
        if os.environ.get("K_SERVICE"):
            return JSONResponse(
                {"detail": "Service misconfigured: PIPELINE_SHARED_SECRET is not set"}, status_code=503
            )
        return await call_next(request)
    if not hmac.compare_digest(request.headers.get("x-pipeline-secret", ""), PIPELINE_SHARED_SECRET):
        return JSONResponse({"detail": "Unauthorized"}, status_code=401)
    return await call_next(request)


def _parse_uuid(value: str, what: str) -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except ValueError:
        raise HTTPException(status_code=404, detail=f"{what} not found") from None


# Keys the service starts without but needs for its main features: Groq for every AI step,
# Tavily for competitor/source search and funding lookups. Reported by /health (which stays
# 200, so Cloud Run probes pass) instead of surfacing later as an opaque KeyError.
FEATURE_SETTINGS = ("GROQ_API_KEY", "TAVILY_API_KEY")


def missing_settings() -> list[str]:
    return [name for name in FEATURE_SETTINGS if not os.environ.get(name, "").strip()]


def feature_enabled(name: str) -> bool:
    """Switches for expensive steps (find.md #38), read on every use so a changed setting
    takes effect on the next request: AUTO_FUNDING_LOOKUP and AUTO_PRICE_EXTRACTION (the
    automatic steps after a run; the founder's own refresh buttons keep working) and
    CHAT_ENABLED. On unless set to false/0/no/off."""
    return os.environ.get(name, "true").strip().lower() not in ("false", "0", "no", "off")


def _require_chat_enabled() -> None:
    if not feature_enabled("CHAT_ENABLED"):
        raise HTTPException(status_code=503, detail="Chat is turned off for now. Please try again later.")


def _require_web_search() -> None:
    """Fails fast, before any paid LLM call, when the search key is missing."""
    if "TAVILY_API_KEY" in missing_settings():
        raise HTTPException(status_code=503, detail="Web search is not configured (TAVILY_API_KEY is missing)")


@app.get("/health")
def health():
    # The database is behind the code (schema.sql not applied): most features would fail, so
    # this check fails too, where a deploy or uptime check will notice. Missing settings only
    # break some features, so those stay a note on a passing check.
    if _schema_problems:
        return JSONResponse({"status": "schema_behind", "schema_problems": _schema_problems}, status_code=503)
    body: dict = {"status": "ok"}
    missing = missing_settings()
    if missing:
        body["missing_settings"] = missing
    return body


# --- Demo mode (find.md section 8) ---------------------------------------------------------
# One shared, read-only account (profiles.is_demo, set by backend/db/demo_seed.py). Its data is
# invented, so it is never run; visitors may chat with it live, within a shared hourly cap.

DEMO_CHAT_LIMIT_PER_HOUR = env_int("DEMO_CHAT_LIMIT_PER_HOUR", 40)
# Per-minute caps keep a burst of demo traffic from taking the request slots (4 per instance,
# 3 instances), the single PDF browser and the shared Groq token budget from real users.
DEMO_CHAT_LIMIT_PER_MINUTE = env_int("DEMO_CHAT_LIMIT_PER_MINUTE", 5)
DEMO_PDF_LIMIT_PER_MINUTE = env_int("DEMO_PDF_LIMIT_PER_MINUTE", 3)


def _demo_user_ids(session) -> set[uuid.UUID]:
    return set(session.execute(text("SELECT id FROM profiles WHERE is_demo")).scalars())


def _is_demo_user(session, user_id: uuid.UUID | None) -> bool:
    return user_id is not None and user_id in _demo_user_ids(session)


@app.post("/demo/session")
def demo_session() -> dict:
    """A one-time sign-in token for the demo account, from Supabase's admin API (no email is
    sent). The frontend's /api/demo/login exchanges it for a normal session cookie, so there is
    no demo password to store, and a visitor changing the password breaks nothing."""
    with SessionLocal() as session:
        emails = session.execute(
            text("SELECT u.email FROM auth.users u JOIN profiles p ON p.id = u.id WHERE p.is_demo")
        ).scalars().all()
    supabase_url = os.environ.get("SUPABASE_URL", "").rstrip("/")
    service_key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")
    if len(emails) != 1 or not supabase_url or not service_key:
        raise HTTPException(status_code=503, detail="The demo isn't set up")
    try:
        response = requests.post(
            f"{supabase_url}/auth/v1/admin/generate_link",
            json={"type": "magiclink", "email": emails[0]},
            headers={"Authorization": f"Bearer {service_key}", "apikey": service_key},
            timeout=15,
        )
        response.raise_for_status()
        return {"token_hash": response.json()["hashed_token"]}
    except Exception:
        logger.exception("Could not create a demo sign-in token")
        raise HTTPException(status_code=502, detail="The demo is unavailable right now") from None


def _use_demo_allowance(session, action: str, limits: list[tuple[int, int, str]]) -> None:
    """Counts one use of `action` against caps all demo visitors share. `limits` holds
    (max uses, window in seconds, message when reached). Locked, so simultaneous requests can't
    all slip under a cap. Records nothing but the action: visitors share the account and can
    read its audit rows."""
    session.execute(text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": f"demo:{action}"})
    for limit, seconds, message in limits:
        used = session.execute(
            text("SELECT count(*) FROM audit_events WHERE action = :action "
                 "AND created_at > now() - make_interval(secs => :secs)"),
            {"action": action, "secs": seconds},
        ).scalar_one()
        if used >= limit:
            session.rollback()
            raise HTTPException(status_code=429, detail=message)
    session.execute(text("INSERT INTO audit_events (action) VALUES (:action)"), {"action": action})
    session.commit()


def _use_demo_chat_allowance(session) -> None:
    _use_demo_allowance(session, "demo_chat", [
        (DEMO_CHAT_LIMIT_PER_MINUTE, 60, "The demo is busy this minute. Try again in a minute."),
        (DEMO_CHAT_LIMIT_PER_HOUR, 3600, "The demo has had a lot of questions this hour. Try again later."),
    ])


# --- Running the pipeline ------------------------------------------------------------------


def claim_run(company_id: uuid.UUID) -> uuid.UUID | None:
    """Atomically marks a company as running and returns the new run's id, or None if the
    company doesn't exist or a live run is already in progress. Prevents a double-click (or the
    scheduler overlapping a manual run) from processing the same sources twice and creating
    duplicate signals. Pass the id to execute_claimed_run."""
    now = datetime.now(timezone.utc)
    run_id = uuid.uuid4()
    with SessionLocal() as session:
        claimed = session.execute(
            update(TargetCompany)
            .where(
                TargetCompany.id == company_id,
                or_(
                    TargetCompany.run_status.is_(None),
                    TargetCompany.run_status != "running",
                    func.coalesce(TargetCompany.run_heartbeat_at, TargetCompany.run_started_at)
                    < now - RUN_STALE_AFTER,
                ),
            )
            .values(run_status="running", run_started_at=now, run_heartbeat_at=now,
                    run_finished_at=None, run_id=run_id)
            .returning(TargetCompany.id)
        ).first()
        session.commit()
    return run_id if claimed is not None else None


def _finish_run(company_id: uuid.UUID, run_id: uuid.UUID, status: str) -> None:
    """Records a run's outcome, unless a newer run has since taken the company over."""
    with SessionLocal() as session:
        session.execute(
            update(TargetCompany)
            .where(TargetCompany.id == company_id, TargetCompany.run_id == run_id)
            .values(run_status=status, run_finished_at=datetime.now(timezone.utc))
        )
        session.commit()


def _beat(company_id: uuid.UUID, run_id: uuid.UUID, stop: threading.Event) -> None:
    while not stop.wait(RUN_HEARTBEAT_INTERVAL_SECONDS):
        try:
            with SessionLocal() as session:
                session.execute(
                    update(TargetCompany)
                    .where(TargetCompany.id == company_id, TargetCompany.run_id == run_id)
                    .values(run_heartbeat_at=datetime.now(timezone.utc))
                )
                session.commit()
        except Exception:
            logger.exception("Could not write the run heartbeat for %s", company_id)


def execute_claimed_run(company_id: uuid.UUID, run_id: uuid.UUID) -> dict:
    """Runs the pipeline for a company already claimed via claim_run(), and records the
    outcome (done / skipped / failed) where the frontend polls for it. Writes a heartbeat
    while the pipeline runs."""
    stop = threading.Event()
    heartbeat = threading.Thread(target=_beat, args=(company_id, run_id, stop), daemon=True)
    heartbeat.start()
    try:
        report = run_pipeline_for_target(company_id)
    except Exception:
        logger.exception("Pipeline run failed for target company %s", company_id)
        stop.set()
        _finish_run(company_id, run_id, "failed")
        return {"target_company_id": str(company_id), "status": "failed"}
    finally:
        stop.set()
    status = "skipped" if report is None else "done"
    _finish_run(company_id, run_id, status)
    # After the run is marked finished, so the founder sees their report without waiting on
    # this; the Market section fills in a minute later.
    if feature_enabled("AUTO_FUNDING_LOOKUP"):
        try:
            lookup_missing_funding(company_id)
        except Exception:
            logger.exception("Automatic funding lookup failed for target company %s", company_id)
    if feature_enabled("AUTO_PRICE_EXTRACTION"):
        try:
            refresh_company_prices(company_id)
        except Exception:
            logger.exception("Automatic price extraction failed for target company %s", company_id)
    return {
        "target_company_id": str(company_id),
        "status": status,
        "report_id": str(report.id) if report else None,
    }


@app.post("/run/{target_company_id}", status_code=202)
def trigger_run(target_company_id: str) -> dict:
    """Starts a run in the background and returns immediately. A full run (scraping,
    Playwright, several LLM calls) takes minutes — far longer than the frontend's serverless
    request limit — so the caller polls target_companies.run_status instead of waiting.

    Requires the Cloud Run service to keep CPU allocated outside requests
    (`--no-cpu-throttling`), otherwise the background thread is starved once this returns.
    """
    company_id = _parse_uuid(target_company_id, "Company")
    with SessionLocal() as session:
        company = session.get(TargetCompany, company_id)
        if company is None:
            raise HTTPException(status_code=404, detail="Company not found")
        if _is_demo_user(session, company.owner_id):
            raise HTTPException(status_code=403, detail="Runs are disabled in the demo")
    run_id = claim_run(company_id)
    if run_id is None:
        raise HTTPException(status_code=409, detail="A run is already in progress for this company")
    threading.Thread(target=execute_claimed_run, args=(company_id, run_id), daemon=True).start()
    return {"status": "running"}


def _latest_activity(session, company_id: uuid.UUID) -> datetime | None:
    """The later of the company's latest report and its sources' latest successful check. A
    run with no changes produces no report, so the report time alone would make a quiet
    company look overdue every single day."""
    latest_report_at = session.execute(
        select(func.max(Report.created_at)).where(Report.target_company_id == company_id)
    ).scalar_one_or_none()
    latest_check_at = session.execute(
        select(func.max(Source.last_checked_at))
        .join(Source.competitor)
        .where(Competitor.target_company_id == company_id)
    ).scalar_one_or_none()
    timestamps = [
        t if t.tzinfo else t.replace(tzinfo=timezone.utc) for t in (latest_report_at, latest_check_at) if t
    ]
    return max(timestamps) if timestamps else None


def _is_report_due(session, target_company: TargetCompany) -> bool:
    """Due once report_interval_days have passed since the company was last checked, or
    immediately if it never has been."""
    latest = _latest_activity(session, target_company.id)
    if latest is None:
        return True
    elapsed = datetime.now(timezone.utc) - latest
    return elapsed >= timedelta(days=target_company.report_interval_days) - DUE_CHECK_GRACE


def run_pipeline_for_all_active_companies() -> list[dict]:
    """The scheduled pass: run every company whose interval has elapsed, most overdue first,
    isolating failures so one company's errors don't block the rest. Called daily by Cloud
    Scheduler (infra/scheduler_config.yaml); each company's own interval decides whether it
    actually runs that day."""
    started = time.monotonic()
    with SessionLocal() as session:
        demo_owners = _demo_user_ids(session)
        companies = [c for c in session.execute(select(TargetCompany)).scalars() if c.owner_id not in demo_owners]
        never = datetime.min.replace(tzinfo=timezone.utc)
        due = sorted(
            (c for c in companies if _is_report_due(session, c)),
            key=lambda c: _latest_activity(session, c.id) or never,
        )
        due_ids = [c.id for c in due]

    results = []
    for company_id in due_ids:
        if time.monotonic() - started > SCHEDULED_TIME_BUDGET_SECONDS:
            logger.warning("Time budget reached; %d due companies deferred to the next pass",
                           len(due_ids) - len(results))
            break
        run_id = claim_run(company_id)
        if run_id is None:
            results.append({"target_company_id": str(company_id), "status": "already_running"})
            continue
        results.append(execute_claimed_run(company_id, run_id))
    return results


def run_pipeline_for_target(
    target_company_id: uuid.UUID | str,
    week_start: date | None = None,
    week_end: date | None = None,
) -> Report | None:
    """Collects every source of one company and, if anything new turned up, assembles a
    report. Returns None (no report) when there's nothing new to report."""
    company_id = uuid.UUID(str(target_company_id))
    session = SessionLocal()
    try:
        target_company = session.get(TargetCompany, company_id)
        if target_company is None:
            raise ValueError(f"Target company {company_id} not found")

        # The report period matches the company's own interval (not always 7 days).
        week_end = week_end or date.today()
        week_start = week_start or (week_end - timedelta(days=target_company.report_interval_days))
        sources = session.execute(
            select(Source).join(Source.competitor).where(Competitor.target_company_id == company_id)
        ).scalars().all()

        new_signal_count = 0
        for source in sources:
            try:
                # A savepoint per source: if anything fails part-way (Groq rate limit, bad
                # JSON, a scrape error), the new snapshot and content hash are rolled back
                # with it. Previously they were committed anyway, so the next run saw an
                # unchanged hash and that change was never reported.
                with session.begin_nested():
                    if _process_source(session, source) is not None:
                        new_signal_count += 1
                source.status = "active"
            except Exception:
                logger.exception("Source %s failed, marking broken and continuing", source.url)
                source.status = "broken"
        session.commit()

        # Re-query this company's not-yet-reported signals rather than using this run's own:
        # a signal is only "spent" once a persisted report includes it, so if an earlier
        # run's report generation failed, its signals are picked up here.
        reported_ids = {
            sid
            for ids in session.execute(
                select(Report.signal_ids).where(Report.target_company_id == company_id)
            ).scalars()
            if ids
            for sid in ids
        }
        report_signals = session.execute(
            select(Signal)
            .join(Signal.source)
            .join(Source.competitor)
            .where(Competitor.target_company_id == company_id, Signal.id.not_in(reported_ids))
            .order_by(Signal.created_at)
        ).scalars().all()

        if not report_signals:
            # Nothing new — skip the report rather than spend LLM calls on an empty one. The
            # sources' last_checked_at (committed above) records the check, so the company
            # isn't due again until a full interval has passed.
            logger.info("No new signals for target %s, skipping report", company_id)
            return None

        try:
            report = assemble_report(session, target_company, week_start, week_end, list(report_signals))
            session.commit()
            session.refresh(report)
        except Exception:
            # The signals are already committed above, so they're picked up again next run.
            session.rollback()
            logger.exception(
                "Report generation failed for target %s (%d signals pending, recoverable on next run)",
                company_id, len(report_signals),
            )
            raise

        logger.info("Report %s generated with %d signals (%d new this run)",
                    report.id, len(report_signals), new_signal_count)
        return report
    finally:
        session.close()


def _process_source(session, source: Source) -> Signal | None:
    """Collect, detect, analyze, validate, and score one source. Returns the new signal, if any."""
    collector = COLLECTOR_BY_SOURCE_TYPE[source.source_type](source.url)

    collected = collector.collect(source.last_content_hash)
    # Every successful fetch counts as a check, changed or not — _is_report_due() relies on it.
    source.last_checked_at = datetime.now(timezone.utc)
    if collected is None:
        logger.info("No change for %s", source.url)
        return None

    latest_snapshot = session.execute(
        select(Snapshot)
        .where(Snapshot.source_id == source.id)
        .order_by(Snapshot.fetched_at.desc(), Snapshot.id.desc())  # ties: find.md #32
        .limit(1)
    ).scalar_one_or_none()

    content = collected.normalized_content
    old_content = latest_snapshot.content if latest_snapshot else None
    change = detect_change(old_content, content) if old_content is not None else None
    if change is not None and not change.is_real:
        # Only noise changed (whitespace, punctuation, a year). Remember the new hash so it
        # isn't re-checked, but don't store a snapshot or bother the LLM.
        logger.info("Noise-only change for %s (similarity %.4f)", source.url, change.similarity)
        source.last_content_hash = collected.content_hash
        return None

    new_embedding = embed(content)
    related_context = retrieve_related_context(session, source, new_embedding)

    new_snapshot = Snapshot(
        source_id=source.id, content=content, content_hash=collected.content_hash, embedding=new_embedding
    )
    session.add(new_snapshot)
    session.flush()
    source.last_content_hash = collected.content_hash

    if change is None:
        logger.info("First snapshot for %s, summarizing as a baseline", source.url)
        analyst_output = summarize_baseline(source, content, related_context)
    else:
        logger.info("Candidate change for %s (similarity %.4f, %d regions)",
                    source.url, change.similarity, len(change.regions))
        analyst_output = analyze_change(source, old_content, content, related_context, change.regions)
        if analyst_output.significance == "none":
            # The snapshot is kept (it's the new "latest" to diff against), but no signal.
            logger.info("Analyst rated the change insignificant for %s: %s", source.url, analyst_output.what_changed)
            return None

    validated = validate_signal(analyst_output, content, old_content)
    signal = Signal(
        source_id=source.id,
        old_snapshot_id=latest_snapshot.id if latest_snapshot else None,
        new_snapshot_id=new_snapshot.id,
        similarity_score=change.similarity if change else None,
        what_changed=analyst_output.what_changed,
        why_it_matters=analyst_output.why_it_matters,
        suggested_response=analyst_output.suggested_response,
        priority=score_signal(source.source_type, analyst_output.significance),
        validated=validated,
        is_baseline=change is None,
    )
    session.add(signal)
    session.flush()
    if not validated:
        logger.warning("Signal %s failed validation — kept but flagged, not silently dropped", signal.id)
    return signal


# --- Reports -------------------------------------------------------------------------------


@app.get("/reports/{report_id}/pdf")
def report_pdf(report_id: str) -> Response:
    """Renders a report's PDF on demand. Same trust model as the other routes: the frontend's
    /api/reports/[id]/pdf checks the caller can see this report (RLS) before calling here."""
    with SessionLocal() as session:
        report = session.get(Report, _parse_uuid(report_id, "Report"))
        if report is None:
            raise HTTPException(status_code=404, detail="Report not found")
        owner_id = session.execute(
            select(TargetCompany.owner_id).where(TargetCompany.id == report.target_company_id)
        ).scalar_one_or_none()
        if _is_demo_user(session, owner_id):
            # Demo PDFs can be asked for by anyone, signed in or not; one browser renders them all.
            _use_demo_allowance(session, "demo_pdf", [
                (DEMO_PDF_LIMIT_PER_MINUTE, 60, "The demo is busy this minute. Try again in a minute."),
            ])
        pdf = render_report_pdf(session, report)
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="founders-radar-report-{report_id}.pdf"'},
    )


# --- Market data ---------------------------------------------------------------------------

STOCK_FETCH_WORKERS = 8


@app.get("/market/{target_company_id}/stocks")
def company_stock_prices(target_company_id: str) -> dict:
    """About a year of daily closes for every competitor of this company that has a ticker.
    A ticker that fails (unknown symbol, provider down) is reported in `errors` rather than
    failing the whole response. Same trust model as the other routes: the frontend's
    /api/companies/[id]/market route has already checked ownership."""
    company_id = _parse_uuid(target_company_id, "Company")
    with SessionLocal() as session:
        if session.get(TargetCompany, company_id) is None:
            raise HTTPException(status_code=404, detail="Company not found")
        competitors = session.execute(
            select(Competitor)
            .where(Competitor.target_company_id == company_id, Competitor.stock_ticker.is_not(None))
            .order_by(Competitor.is_self.desc(), Competitor.name)
        ).scalars().all()
        targets = [(str(c.id), c.name, c.stock_ticker) for c in competitors]

    def load(target):
        competitor_id, name, ticker = target
        try:
            history = fetch_price_history(ticker)
        except Exception as exc:  # unknown symbol, provider outage — reported per ticker
            logger.warning("Stock prices for %s (%s) failed: %s", name, ticker, exc)
            return None, {"competitor_id": competitor_id, "name": name, "ticker": ticker, "error": str(exc)[:200]}
        return {
            "competitor_id": competitor_id,
            "name": name,
            "ticker": history.ticker,
            "currency": history.currency,
            "points": [{"date": p.date.isoformat(), "close": p.close} for p in history.points],
        }, None

    series, errors = [], []
    if targets:
        with ThreadPoolExecutor(max_workers=min(STOCK_FETCH_WORKERS, len(targets))) as pool:
            for ok, err in pool.map(load, targets):
                if ok:
                    series.append(ok)
                else:
                    errors.append(err)
    return {"series": series, "errors": errors}


class CompetitorGone(Exception):
    """The competitor was deleted while its market data was being refreshed."""


@app.post("/market/competitors/{competitor_id}/funding")
def refresh_competitor_funding(competitor_id: str) -> dict:
    """Looks up one competitor's funding rounds (web search + LLM) and replaces its stored
    rounds. One competitor per request keeps each call well inside the frontend's serverless
    time limit; the frontend refreshes a company's competitors one after another. If the
    lookup fails, the previously stored rounds are left untouched."""
    _require_web_search()
    cid = _parse_uuid(competitor_id, "Competitor")
    with SessionLocal() as session:
        competitor = session.get(Competitor, cid)
        if competitor is None:
            raise HTTPException(status_code=404, detail="Competitor not found")
        name, website = competitor.name, competitor.website
    try:
        with wait_budget(INTERACTIVE_LLM_WAIT_SECONDS):
            round_count, ticker = _refresh_funding(cid, name, website)
    except CompetitorGone:
        raise HTTPException(status_code=404, detail="Competitor not found") from None
    except Exception:
        logger.exception("Funding lookup failed for %s", name)
        raise HTTPException(status_code=502, detail="Funding lookup failed — try again later") from None
    return {"rounds": round_count, "ticker": ticker}


def _refresh_funding(competitor_id: uuid.UUID, name: str, website: str | None) -> tuple[int, str | None]:
    """Looks up one competitor's funding (web search + LLM), replaces its stored rounds and
    fills in a stock ticker if it's publicly traded. Returns (rounds now stored, ticker).
    Raises without touching stored data if the lookup fails. A lookup that finds no rounds
    keeps the stored ones: a search glitch shouldn't erase a funding history (find.md #9).

    No database session is open during the search and AI call; the result is written in its
    own short transaction afterwards (find.md #20)."""
    profile = find_funding(name, website)
    with SessionLocal() as session:
        competitor = session.get(Competitor, competitor_id)
        if competitor is None:
            raise CompetitorGone(competitor_id)
        _lock_competitor_market_rows(session, competitor_id)
        if profile.rounds:
            session.execute(delete(FundingRoundRow).where(FundingRoundRow.competitor_id == competitor_id))
            for r in profile.rounds:
                session.add(FundingRoundRow(
                    competitor_id=competitor_id, round=r.round, announced_on=r.announced_on,
                    amount_usd=r.amount_usd, valuation_usd=r.valuation_usd, investors=r.investors,
                    source_url=r.source_url,
                ))
        # Fill in or correct a ticker the lookup itself set earlier; never overwrite one the
        # founder set, and never clear one because a lookup came back empty (find.md #28).
        # A ticker the founder removed stays removed (ticker_cleared, set by the database).
        if profile.ticker and ((competitor.stock_ticker is None and not competitor.ticker_cleared)
                               or competitor.ticker_auto):
            competitor.stock_ticker = profile.ticker
            competitor.ticker_auto = True
        competitor.funding_checked_at = datetime.now(timezone.utc)
        ticker = competitor.stock_ticker
        session.commit()
        count = session.execute(
            select(func.count()).select_from(FundingRoundRow).where(FundingRoundRow.competitor_id == competitor_id)
        ).scalar_one()
        session.commit()
    return count, ticker


# The frontend's price/funding routes give up after 60s (maxDuration); rate-limit waiting is
# kept well inside that, leaving time for the search and the AI call themselves.
INTERACTIVE_LLM_WAIT_SECONDS = 30.0


def _lock_competitor_market_rows(session, competitor_id: uuid.UUID) -> None:
    """Serializes replacing one competitor's funding rounds / price plans. Two refreshes at
    once (a click while the post-run refresh runs, or a double click) would otherwise both
    delete the old rows and both insert, storing everything twice. A transaction-scoped
    Postgres advisory lock: released by the caller's commit or rollback. Taken only after the
    slow search/LLM step, so no lock is ever held while waiting on Groq."""
    session.execute(text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": f"market:{competitor_id}"})


FUNDING_RECHECK_AFTER = timedelta(days=30)


def lookup_missing_funding(company_id: uuid.UUID) -> None:
    """After a run, looks up funding/ticker for competitors never checked, or not checked for
    FUNDING_RECHECK_AFTER (new rounds get announced; find.md #27), so the Market section stays
    filled in without the founder having to ask. One
    competitor at a time (each is a search + LLM call); one failure doesn't stop the rest,
    and a competitor that failed stays unchecked, so the next run tries it again."""
    recheck_before = datetime.now(timezone.utc) - FUNDING_RECHECK_AFTER
    with SessionLocal() as session:
        unchecked = session.execute(
            select(Competitor.id, Competitor.name, Competitor.website).where(
                Competitor.target_company_id == company_id,
                or_(Competitor.funding_checked_at.is_(None), Competitor.funding_checked_at < recheck_before),
            )
        ).all()
    for competitor_id, name, website in unchecked:
        try:
            _refresh_funding(competitor_id, name, website)
        except CompetitorGone:
            continue
        except Exception:
            logger.exception("Automatic funding lookup failed for %s", name)


@app.post("/market/competitors/{competitor_id}/prices")
def refresh_competitor_prices(competitor_id: str) -> dict:
    """Extracts plan prices from this competitor's latest pricing-page snapshot(s). Only
    re-extracts a page whose content changed since last time, so it's cheap to call often.
    One competitor per request, for the same serverless time limit reason as funding."""
    cid = _parse_uuid(competitor_id, "Competitor")
    with SessionLocal() as session:
        competitor = session.get(Competitor, cid)
        if competitor is None:
            raise HTTPException(status_code=404, detail="Competitor not found")
        name = competitor.name
    try:
        with wait_budget(INTERACTIVE_LLM_WAIT_SECONDS):
            plan_count = _refresh_prices(cid, name)
    except CompetitorGone:
        raise HTTPException(status_code=404, detail="Competitor not found") from None
    except Exception:
        logger.exception("Price extraction failed for %s", name)
        raise HTTPException(status_code=502, detail="Price extraction failed — try again later") from None
    return {"plans": plan_count}


def _latest_pricing_snapshots(competitor_id: uuid.UUID) -> list[tuple[uuid.UUID, str, str]]:
    """(source id, content hash, content) of the newest snapshot of each pricing page whose
    plans haven't been extracted from that exact version yet."""
    pending = []
    with SessionLocal() as session:
        sources = session.execute(
            select(Source.id, Source.prices_checked_hash)
            .where(Source.competitor_id == competitor_id, Source.source_type == "pricing")
        ).all()
        for source_id, checked_hash in sources:
            snapshot = session.execute(
                select(Snapshot.content_hash, Snapshot.content)
                .where(Snapshot.source_id == source_id)
                .order_by(Snapshot.fetched_at.desc(), Snapshot.id.desc())  # ties: find.md #32
                .limit(1)
            ).first()
            if snapshot is None:
                continue  # never fetched, or broken: old plans, if any, are kept
            if snapshot.content_hash in (checked_hash, _stored_price_hash(session, source_id)):
                continue  # page unchanged since it was last extracted (or found to list no plans)
            pending.append((source_id, snapshot.content_hash, snapshot.content))
    return pending


def _stored_price_hash(session, source_id: uuid.UUID) -> str | None:
    return session.execute(
        select(PricePlanRow.source_hash).where(PricePlanRow.source_id == source_id).limit(1)
    ).scalar_one_or_none()


def _refresh_prices(competitor_id: uuid.UUID, name: str) -> int:
    """Returns the number of plans now stored for this competitor. No database session is
    open during the AI call (find.md #20): pages to extract are read first, each result is
    written in its own short transaction."""
    for source_id, content_hash, content in _latest_pricing_snapshots(competitor_id):
        plans = extract_price_plans(name, content)
        if not plans:
            # Nothing extracted: keep what's stored (find.md #9), and remember this page version
            # so it isn't sent to the AI again until it changes (#26). An AI error raises
            # instead, so it is retried next time.
            with SessionLocal() as session:
                session.execute(update(Source).where(Source.id == source_id).values(prices_checked_hash=content_hash))
                session.commit()
            continue
        with SessionLocal() as session:
            if session.get(Competitor, competitor_id) is None:
                raise CompetitorGone(competitor_id)
            _lock_competitor_market_rows(session, competitor_id)
            # Another refresh may have stored this exact page version while we were extracting.
            if _stored_price_hash(session, source_id) == content_hash:
                session.commit()  # releases the lock
                continue
            session.execute(delete(PricePlanRow).where(PricePlanRow.source_id == source_id))
            for position, plan in enumerate(plans):
                session.add(PricePlanRow(
                    competitor_id=competitor_id, source_id=source_id, plan=plan.plan, price=plan.price,
                    currency=plan.currency, billing_period=plan.billing_period,
                    monthly_price=plan.monthly_price, unit=plan.unit, position=position,
                    source_hash=content_hash,
                ))
            session.commit()
    with SessionLocal() as session:
        return session.execute(
            select(func.count()).select_from(PricePlanRow).where(PricePlanRow.competitor_id == competitor_id)
        ).scalar_one()


def refresh_company_prices(company_id: uuid.UUID) -> None:
    """After a run: re-extracts plan prices for any competitor whose pricing page changed.
    One competitor at a time; one failure doesn't stop the rest."""
    with SessionLocal() as session:
        competitors = session.execute(
            select(Competitor.id, Competitor.name).where(Competitor.target_company_id == company_id)
        ).all()
    for competitor_id, name in competitors:
        try:
            _refresh_prices(competitor_id, name)
        except CompetitorGone:
            continue
        except Exception:
            logger.exception("Automatic price extraction failed for %s", name)


# --- Discovery -----------------------------------------------------------------------------


class DiscoverCompetitorsRequest(BaseModel):
    company_name: str = Field(min_length=1, max_length=200)
    website: str | None = Field(default=None, max_length=500)
    description: str | None = Field(default=None, max_length=2000)


class DiscoverSourcesRequest(BaseModel):
    competitor_name: str = Field(min_length=1, max_length=200)
    website: str | None = Field(default=None, max_length=500)


@app.post("/discover/competitors")
def discover_competitors(body: DiscoverCompetitorsRequest) -> dict:
    """Proposes candidate competitors — never written to the DB here. The frontend shows
    these for the user to review/edit/remove before anything is saved (docs/09-v2-plan.md)."""
    if not body.company_name.strip():
        raise HTTPException(status_code=422, detail="company_name must not be blank")
    _require_web_search()
    candidates = find_competitors(body.company_name.strip(), body.website or None, body.description or None)
    return {"competitors": [c.__dict__ for c in candidates]}


@app.post("/discover/sources")
def discover_sources(body: DiscoverSourcesRequest) -> dict:
    """Proposes candidate source URLs for one competitor — same review-before-save flow."""
    if not body.competitor_name.strip():
        raise HTTPException(status_code=422, detail="competitor_name must not be blank")
    _require_web_search()
    candidates = find_sources(body.competitor_name.strip(), body.website or None)
    return {"sources": [c.__dict__ for c in candidates]}


# --- Chat ----------------------------------------------------------------------------------


class ChatRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    # The signed-in user asking (auth.users.id). The frontend's /api/chat sends it only after
    # checking the session, so chat requires a login, and each person's history stays theirs.
    user_id: uuid.UUID


# Per user, per hour, across all their chats. A message is a live Groq call, so this bounds
# cost and abuse without one person using up the limit for everyone else.
CHAT_RATE_LIMIT_PER_HOUR = 30
# Past messages loaded for context — matches backend/chat/qa.py's HISTORY_TURNS_KEPT.
CHAT_HISTORY_ROWS = 6
# How many of a company's most recent signals to always include for orientation-type
# questions ("anything new this month?") that semantic search alone wouldn't surface well.
COMPANY_CHAT_RECENT_SIGNALS = 8
# Snapshots pulled via pgvector similarity search against the question — the RAG step that
# answers specific factual questions ("what's Drata's current pricing?").
COMPANY_CHAT_RELEVANT_SNAPSHOTS = 5


def _check_chat_rate_limit(session, user_id: uuid.UUID) -> None:
    since = datetime.now(timezone.utc) - timedelta(hours=1)
    count = session.execute(
        select(func.count())
        .select_from(ChatMessageRow)
        .where(
            ChatMessageRow.user_id == user_id,
            ChatMessageRow.role == "user",
            ChatMessageRow.created_at >= since,
        )
    ).scalar_one()
    if count >= CHAT_RATE_LIMIT_PER_HOUR:
        raise HTTPException(
            status_code=429, detail=f"Rate limit reached: max {CHAT_RATE_LIMIT_PER_HOUR} questions/hour"
        )


def _load_chat_history(session, scope: str, subject_id: uuid.UUID, user_id: uuid.UUID) -> list[ChatMessage]:
    """This person's own earlier messages only: on a shared or public report, other viewers'
    questions must never reach the AI (find.md #5)."""
    rows = session.execute(
        select(ChatMessageRow)
        .where(
            ChatMessageRow.scope == scope,
            ChatMessageRow.subject_id == subject_id,
            ChatMessageRow.user_id == user_id,
        )
        .order_by(ChatMessageRow.created_at.desc())
        .limit(CHAT_HISTORY_ROWS)
    ).scalars().all()
    return [ChatMessage(role=r.role, content=r.content) for r in reversed(rows)]


def _signal_context(s: Signal, include_content: bool) -> SignalContext:
    return SignalContext(
        competitor_name=s.source.competitor.name,
        source_type=s.source.source_type,
        source_url=s.source.url,
        priority=s.priority,
        is_baseline=s.is_baseline,
        what_changed=s.what_changed,
        why_it_matters=s.why_it_matters,
        suggested_response=s.suggested_response,
        old_content=s.old_snapshot.content if include_content and s.old_snapshot else None,
        new_content=s.new_snapshot.content if include_content and s.new_snapshot else None,
        created_at=None if include_content else str(s.created_at.date()),
    )


def _stream_chat_answer(
    session,
    scope: str,
    subject_id: uuid.UUID,
    user_id: uuid.UUID,
    system_prompt: str,
    history: list[ChatMessage],
    question: str,
    persist: bool = True,
) -> StreamingResponse:
    """Streams the answer token-by-token, then persists it once generation finishes. The
    session stays open past this function's return — StreamingResponse pulls from `generate()`
    lazily, after the route handler has returned — so it's closed in the generator's `finally`."""

    def generate():
        chunks: list[str] = []
        try:
            for delta in stream_answer(system_prompt, history, question):
                chunks.append(delta)
                yield delta
        except RateLimitError:
            logger.warning("Chat answer rate-limited (%s %s)", scope, subject_id)
            if not chunks:
                yield "The AI is busy right now (too many questions at once). Please try again in a minute."
        except Exception:
            logger.exception("Chat generation failed (%s %s)", scope, subject_id)
            if not chunks:
                yield "Sorry, something went wrong answering that. Please try again."
        finally:
            try:
                answer = "".join(chunks)
                if answer and persist:
                    session.add(ChatMessageRow(
                        scope=scope, subject_id=subject_id, role="assistant", content=answer, user_id=user_id
                    ))
                    session.commit()
            finally:
                session.close()

    return StreamingResponse(generate(), media_type="text/plain")


@app.post("/chat/report/{report_id}")
def chat_about_report(report_id: str, body: ChatRequest) -> StreamingResponse:
    """Report-scoped Q&A. The frontend's /api/chat route has already checked the caller can
    see this report (owner, invited, or public) before calling here."""
    _require_chat_enabled()
    subject_id = _parse_uuid(report_id, "Report")
    session = SessionLocal()
    try:
        report = session.get(Report, subject_id)
        if report is None:
            raise HTTPException(status_code=404, detail="Report not found")

        demo = _is_demo_user(session, body.user_id)
        if demo:
            _use_demo_chat_allowance(session)  # nothing stored or loaded: visitors share the account
        else:
            _check_chat_rate_limit(session, body.user_id)
        history = [] if demo else _load_chat_history(session, "report", subject_id, body.user_id)

        signals = session.execute(select(Signal).where(Signal.id.in_(report.signal_ids or []))).scalars().all()
        system_prompt = build_report_system_prompt(
            headline=report.headline,
            week_start=str(report.week_start),
            week_end=str(report.week_end),
            executive_summary=report.executive_summary,
            signals=[_signal_context(s, include_content=True) for s in signals],
        )

        if not demo:
            session.add(ChatMessageRow(
                scope="report", subject_id=subject_id, role="user", content=body.question, user_id=body.user_id
            ))
            session.commit()
        return _stream_chat_answer(session, "report", subject_id, body.user_id, system_prompt, history, body.question,
                                   persist=not demo)
    except Exception:
        session.close()
        raise


@app.post("/chat/company/{target_company_id}")
def chat_about_company(target_company_id: str, body: ChatRequest) -> StreamingResponse:
    """Company-wide Q&A. The frontend's /api/chat route has already checked the caller owns
    this company (target_companies RLS is owner-only) before calling here."""
    _require_chat_enabled()
    subject_id = _parse_uuid(target_company_id, "Company")
    session = SessionLocal()
    try:
        target_company = session.get(TargetCompany, subject_id)
        if target_company is None:
            raise HTTPException(status_code=404, detail="Company not found")

        demo = _is_demo_user(session, body.user_id)
        if demo:
            _use_demo_chat_allowance(session)
        else:
            _check_chat_rate_limit(session, body.user_id)
        history = [] if demo else _load_chat_history(session, "company", subject_id, body.user_id)

        competitors = session.execute(
            select(Competitor).where(Competitor.target_company_id == subject_id)
        ).scalars().all()
        competitor_ids = [c.id for c in competitors]

        recent_signal_rows: list[Signal] = []
        relevant_snapshot_rows: list[Snapshot] = []
        if competitor_ids:
            recent_signal_rows = session.execute(
                select(Signal)
                .join(Signal.source)
                .where(Source.competitor_id.in_(competitor_ids))
                .order_by(Signal.created_at.desc())
                .limit(COMPANY_CHAT_RECENT_SIGNALS)
            ).scalars().all()
            relevant_snapshot_rows = session.execute(
                select(Snapshot)
                .join(Snapshot.source)
                .where(Source.competitor_id.in_(competitor_ids), Snapshot.embedding.is_not(None))
                .order_by(Snapshot.embedding.cosine_distance(embed(body.question)))
                .limit(COMPANY_CHAT_RELEVANT_SNAPSHOTS)
            ).scalars().all()

        system_prompt = build_company_system_prompt(
            company_name=target_company.name,
            competitors=[CompetitorSummary(name=c.name, website=c.website, is_self=c.is_self) for c in competitors],
            # Snapshot bodies come via relevant_snapshots instead, to avoid duplicating content.
            recent_signals=[_signal_context(s, include_content=False) for s in recent_signal_rows],
            relevant_snapshots=[
                SnapshotContext(
                    competitor_name=snap.source.competitor.name,
                    source_type=snap.source.source_type,
                    source_url=snap.source.url,
                    fetched_at=str(snap.fetched_at.date()),
                    content=snap.content,
                )
                for snap in relevant_snapshot_rows
            ],
        )

        if not demo:
            session.add(ChatMessageRow(
                scope="company", subject_id=subject_id, role="user", content=body.question, user_id=body.user_id
            ))
            session.commit()
        return _stream_chat_answer(session, "company", subject_id, body.user_id, system_prompt, history, body.question,
                                   persist=not demo)
    except Exception:
        session.close()
        raise
