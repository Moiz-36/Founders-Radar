"""The FastAPI app over HTTP (in-process), plus the scheduled service's entrypoint."""

import sys
import threading
import time
import types
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from backend import main
from backend.db.models import ChatMessage, Report, TargetCompany

client = TestClient(main.app)
MISSING = "00000000-0000-0000-0000-000000000000"


@pytest.fixture
def company(make_company, fake_web):
    fake_web.pages["https://rival.example/pricing"] = "growth plan $199 per month for teams"
    return make_company(owner_id=None, sources={"Rival": [("pricing", "https://rival.example/pricing")]})


def wait_for_run(session, company_id, timeout=60):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        session.expire_all()
        status = session.get(TargetCompany, company_id).run_status
        if status != "running":
            return status
        time.sleep(0.2)
    raise AssertionError("run did not finish")


def test_health_and_shared_secret(monkeypatch):
    assert client.get("/health").json() == {"status": "ok"}
    monkeypatch.setattr(main, "PIPELINE_SHARED_SECRET", "s3cret")
    assert client.post(f"/run/{MISSING}").status_code == 401
    assert client.post(f"/run/{MISSING}", headers={"x-pipeline-secret": "wrong"}).status_code == 401
    assert client.post(f"/run/{MISSING}", headers={"x-pipeline-secret": "s3cret"}).status_code == 404
    assert client.get("/health").status_code == 200  # health stays open for Cloud Run probes


def test_on_cloud_run_a_missing_secret_locks_the_api_instead_of_opening_it(monkeypatch):
    # find.md #8: the secret check was a no-op when PIPELINE_SHARED_SECRET was unset, so a
    # deploy that dropped it left the public Cloud Run URL open to runs, chat and DB writes.
    monkeypatch.setenv("K_SERVICE", "founders-radar-api")  # Cloud Run sets this on every instance
    monkeypatch.setattr(main, "PIPELINE_SHARED_SECRET", "")
    response = client.post(f"/run/{MISSING}")
    assert response.status_code == 503
    assert response.json() == {"detail": "Service misconfigured: PIPELINE_SHARED_SECRET is not set"}
    assert client.post("/discover/competitors", json={"company_name": "Acme"}).status_code == 503
    assert client.get("/health").status_code == 200  # probes still pass


def test_locally_a_missing_secret_is_still_allowed(monkeypatch):
    monkeypatch.delenv("K_SERVICE", raising=False)
    monkeypatch.setattr(main, "PIPELINE_SHARED_SECRET", "")
    assert client.post(f"/run/{MISSING}").status_code == 404  # reached the route


@pytest.mark.parametrize("unset", [["TAVILY_API_KEY"], ["GROQ_API_KEY"], ["GROQ_API_KEY", "TAVILY_API_KEY"]])
def test_health_names_missing_settings(monkeypatch, unset):
    # Without these keys search/AI features can't work, but /health used to say "ok" anyway.
    # It stays 200 (Cloud Run probes must keep passing) and names what's missing.
    for name in unset:
        monkeypatch.delenv(name)
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "missing_settings": unset}


def test_startup_warns_about_missing_settings(monkeypatch, caplog):
    # Shown in the terminal as soon as the backend starts, before anyone clicks a button.
    monkeypatch.delenv("TAVILY_API_KEY")
    with caplog.at_level("WARNING", logger="founders_radar.pipeline"), TestClient(main.app):
        pass
    assert [r.getMessage() for r in caplog.records if r.levelname == "WARNING"] == [
        "Missing settings in .env: TAVILY_API_KEY. Features that need them will fail until they are set."
    ]


def test_startup_is_quiet_when_configured(caplog):
    with caplog.at_level("WARNING", logger="founders_radar.pipeline"), TestClient(main.app):
        pass
    assert not [r for r in caplog.records if r.levelname == "WARNING"]


def test_health_treats_blank_setting_as_missing(monkeypatch):
    # `TAVILY_API_KEY=` (left empty, as in .env.example) is as useless as not set at all.
    monkeypatch.setenv("TAVILY_API_KEY", "  ")
    assert client.get("/health").json() == {"status": "ok", "missing_settings": ["TAVILY_API_KEY"]}


@pytest.mark.parametrize("bad_id", ["not-a-uuid", "1", "'; DROP TABLE reports; --", MISSING])
def test_bad_or_missing_ids_are_404(bad_id):
    assert client.post(f"/run/{bad_id}").status_code == 404
    assert client.get(f"/reports/{bad_id}/pdf").status_code == 404
    body = {"question": "hi", "user_id": str(uuid.uuid4())}
    assert client.post(f"/chat/report/{bad_id}", json=body).status_code == 404
    assert client.post(f"/chat/company/{bad_id}", json=body).status_code == 404


def test_run_starts_in_background_and_rejects_double_start(session, company, fake_llm):
    first = client.post(f"/run/{company}")
    assert first.status_code == 202 and first.json() == {"status": "running"}
    second = client.post(f"/run/{company}")
    if session.get(TargetCompany, company).run_status == "running":
        assert second.status_code == 409
    assert wait_for_run(session, company) == "done"
    assert session.execute(select(Report)).scalars().first() is not None


def test_stale_running_status_does_not_block_forever(session, company, fake_llm):
    session.execute(update(TargetCompany).values(
        run_status="running", run_started_at=datetime.now(timezone.utc) - timedelta(hours=2)))
    session.commit()
    assert client.post(f"/run/{company}").status_code == 202
    assert wait_for_run(session, company) == "done"


@pytest.mark.parametrize(
    "body",
    [{}, {"company_name": ""}, {"company_name": "   "}, {"company_name": "x" * 201},
     {"company_name": "ok", "description": "d" * 2001}, {"company_name": 5}],
)
def test_discover_competitors_validates_input(body):
    assert client.post("/discover/competitors", json=body).status_code == 422


def test_discover_endpoints_return_candidates(monkeypatch):
    from backend.discovery import CompetitorCandidate, SourceCandidate

    monkeypatch.setattr(main, "find_competitors", lambda n, w, d: [CompetitorCandidate("Rival", "https://r", "high")])
    monkeypatch.setattr(main, "find_sources", lambda n, w: [SourceCandidate("news", n)])
    assert client.post("/discover/competitors", json={"company_name": " Acme "}).json() == {
        "competitors": [{"name": "Rival", "website": "https://r", "confidence": "high"}]}
    assert client.post("/discover/sources", json={"competitor_name": "Rival"}).json() == {
        "sources": [{"source_type": "news", "url": "Rival"}]}
    assert client.post("/discover/sources", json={"competitor_name": " "}).status_code == 422


def test_search_features_say_when_search_is_not_configured(monkeypatch):
    # Without a search key these used to crash with a KeyError (500, "Discovery failed"), and
    # competitor discovery made a paid Groq call first. Now: a clear 503, before any work.
    monkeypatch.delenv("TAVILY_API_KEY")

    def must_not_run(*args):
        raise AssertionError("discovery should not start without a search key")

    monkeypatch.setattr(main, "find_competitors", must_not_run)
    monkeypatch.setattr(main, "find_sources", must_not_run)
    monkeypatch.setattr(main, "find_funding", must_not_run)

    for path, body in [
        ("/discover/competitors", {"company_name": "Acme"}),
        ("/discover/sources", {"competitor_name": "Rival"}),
        (f"/market/competitors/{MISSING}/funding", None),
    ]:
        response = client.post(path, json=body)
        assert response.status_code == 503, path
        assert response.json() == {"detail": "Web search is not configured (TAVILY_API_KEY is missing)"}


@pytest.fixture
def report_id(session, company, fake_llm):
    return main.run_pipeline_for_target(company).id


@pytest.fixture
def fake_chat(monkeypatch):
    from backend.chat import qa

    prompts = []

    def stream(messages, max_tokens, **kwargs):
        prompts.append(messages)
        yield "Answer "
        yield "text."

    monkeypatch.setattr(qa, "stream_text", stream)
    return prompts


@pytest.fixture
def asker(make_user):
    return make_user()


def ask(scope, subject, question, user):
    return client.post(f"/chat/{scope}/{subject}", json={"question": question, "user_id": str(user)})


def test_report_chat_streams_persists_and_uses_history(session, report_id, fake_chat, asker):
    response = ask("report", report_id, "What changed?", asker)
    assert response.status_code == 200 and response.text == "Answer text."
    rows = session.execute(select(ChatMessage).order_by(ChatMessage.created_at)).scalars().all()
    assert [(r.role, r.content, r.user_id) for r in rows] == [
        ("user", "What changed?", asker), ("assistant", "Answer text.", asker)]
    assert "$199" in fake_chat[0][0]["content"]  # the report's signals are in the system prompt

    ask("report", report_id, "And?", asker)
    assert [m["content"] for m in fake_chat[1][1:]] == ["What changed?", "Answer text.", "And?"]


def test_report_chat_history_is_private_to_each_user(report_id, fake_chat, make_user):
    # find.md #5: on a public/shared report, every viewer's questions used to be fed to the AI
    # as "history" for the next viewer, who could simply ask what others had asked.
    first, second = make_user(), make_user()
    ask("report", report_id, "Is our layoff plan visible here?", first)
    ask("report", report_id, "What changed?", second)
    assert [m["content"] for m in fake_chat[1][1:]] == ["What changed?"]  # none of the first user's chat


def test_chat_needs_to_know_who_is_asking(report_id, company, fake_chat):
    # find.md #6: the backend refuses chat that isn't from a signed-in user (the frontend
    # sends the user id only after checking the session).
    for scope, subject in (("report", report_id), ("company", company)):
        response = client.post(f"/chat/{scope}/{subject}", json={"question": "hi"})
        assert response.status_code == 422
        response = client.post(f"/chat/{scope}/{subject}", json={"question": "hi", "user_id": "not-a-uuid"})
        assert response.status_code == 422
    assert fake_chat == []  # no AI call was made


def test_chat_rejects_bad_questions(report_id, fake_chat, asker):
    assert ask("report", report_id, "", asker).status_code == 422
    assert ask("report", report_id, "q" * 2001, asker).status_code == 422
    assert client.post(f"/chat/report/{report_id}", json={"user_id": str(asker)}).status_code == 422


def test_chat_rate_limit_is_per_user(session, report_id, company, fake_chat, make_user):
    # Per user, across all their chats: one person can't use up the limit for everyone else,
    # and can't get around it by switching between reports.
    busy, other = make_user(), make_user()
    for _ in range(main.CHAT_RATE_LIMIT_PER_HOUR):
        session.add(ChatMessage(scope="company", subject_id=company, role="user", content="q", user_id=busy))
    session.commit()
    assert ask("report", report_id, "one more", busy).status_code == 429
    assert ask("report", report_id, "my first", other).status_code == 200


def test_chat_llm_failure_gives_a_message_and_saves_nothing(session, report_id, monkeypatch, asker):
    from backend.chat import qa

    def broken(messages, max_tokens, **kwargs):
        raise RuntimeError("groq down")
        yield  # pragma: no cover

    monkeypatch.setattr(qa, "stream_text", broken)
    response = ask("report", report_id, "hi", asker)
    assert "something went wrong" in response.text
    roles = session.execute(select(ChatMessage.role)).scalars().all()
    assert roles == ["user"]


def test_chat_says_the_ai_is_busy_when_rate_limited(session, report_id, monkeypatch, asker):
    # find.md #18: a rate limit looked like a crash ("something went wrong").
    import httpx
    from openai import RateLimitError

    from backend.chat import qa

    def limited(messages, max_tokens, **kwargs):
        response = httpx.Response(429, request=httpx.Request("POST", "https://api.groq.com"))
        raise RateLimitError("try again in 40s", response=response, body=None)
        yield  # pragma: no cover

    monkeypatch.setattr(qa, "stream_text", limited)
    response = ask("report", report_id, "hi", asker)
    assert "busy" in response.text and "try again in a minute" in response.text


def test_company_chat_uses_semantic_search(session, company, report_id, fake_chat, asker):
    response = ask("company", company, "What does growth cost?", asker)
    assert response.status_code == 200
    system = fake_chat[0][0]["content"]
    assert "Rival (competitor)" in system and "growth plan $199" in system


def test_company_chat_with_no_competitors(make_company, fake_chat, asker):
    empty = make_company(name="Empty")
    assert ask("company", empty, "anything?", asker).status_code == 200
    assert "(none tracked yet)" in fake_chat[0][0]["content"]


def test_pdf_endpoint(report_id, monkeypatch):
    monkeypatch.setattr(main, "render_report_pdf", lambda session, report: b"%PDF-1.4 fake")
    response = client.get(f"/reports/{report_id}/pdf")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/pdf"
    assert "attachment" in response.headers["content-disposition"]
    assert response.content.startswith(b"%PDF")


def test_real_pdf_render(session, report_id):
    """Renders through real headless Chromium if Playwright's browser is installed locally."""
    pytest.importorskip("playwright")
    from backend.report.pdf_renderer import render_report_pdf

    try:
        pdf = render_report_pdf(session, session.get(Report, report_id))
    except Exception as exc:  # browser binary not installed on this machine
        if "Executable doesn't exist" in str(exc):
            pytest.skip("Playwright Chromium not installed")
        raise
    assert pdf.startswith(b"%PDF") and len(pdf) > 1000


class CountingPlaywright:
    """Stands in for playwright.sync_api (real Chromium is ~1 GB; two at once is what ran the
    2Gi Cloud Run instance out of memory). Counts browsers open at the same moment."""

    def __init__(self):
        self.lock = threading.Lock()
        self.open_now = 0
        self.most_open = 0
        outer = self

        class Page:
            def route(self, pattern, handler):
                pass

            def goto(self, url, **kwargs):
                time.sleep(0.3)  # long enough for the other thread to try launching too

            def content(self):
                return "<html><body>pricing</body></html>"

            def pdf(self, path, **kwargs):
                Path(path).write_bytes(b"%PDF-1.4 fake")

        class Browser:
            def new_page(self, **kwargs):
                return Page()

            def close(self):
                with outer.lock:
                    outer.open_now -= 1

        class Chromium:
            def launch(self, **kwargs):
                with outer.lock:
                    outer.open_now += 1
                    outer.most_open = max(outer.most_open, outer.open_now)
                return Browser()

        class Context:
            chromium = Chromium()

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        self.module = types.SimpleNamespace(sync_playwright=lambda: Context())


def test_only_one_chromium_runs_at_a_time(session, report_id, monkeypatch):
    # find.md #4: a run rendering a page while someone downloads a PDF (or two runs at once)
    # launched two Chromiums in one instance.
    from backend.collectors.base import render_with_playwright
    from backend.report.pdf_renderer import render_report_pdf

    fake = CountingPlaywright()
    monkeypatch.setitem(sys.modules, "playwright.sync_api", fake.module)
    report = session.get(Report, report_id)
    errors = []

    def guarded(fn):
        try:
            fn()
        except Exception as e:  # noqa: BLE001 - asserted on below
            errors.append(e)

    threads = [
        threading.Thread(target=guarded, args=(lambda: render_with_playwright("https://rival.example/pricing"),)),
        threading.Thread(target=guarded, args=(lambda: render_with_playwright("https://other.example/pricing"),)),
        threading.Thread(target=guarded, args=(lambda: render_report_pdf(session, report),)),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert errors == []
    assert fake.most_open == 1
    assert fake.open_now == 0  # every browser was closed


# --- Scheduled service entrypoint ----------------------------------------------------------


class _Req:
    def __init__(self, body):
        self.body = body

    def get_json(self, silent=False):
        return self.body


def test_scheduled_entrypoint(session, company, fake_llm, monkeypatch):
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parent.parent / "infra" / "cloud_function" / "main.py"
    spec = importlib.util.spec_from_file_location("cloud_function_main", path)
    entry = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(entry)
    monkeypatch.delenv("TARGET_COMPANY_ID", raising=False)

    assert entry.run_weekly_pipeline(_Req({"target_company_id": "nope"}))[1] == 400
    assert entry.run_weekly_pipeline(_Req({"target_company_id": str(uuid.uuid4())}))[1] == 409
    body, status = entry.run_weekly_pipeline(_Req({"target_company_id": str(company)}))
    assert status == 200 and body["status"] == "done"
    body, status = entry.run_weekly_pipeline(_Req({}))
    assert status == 200 and body == {"results": []}  # just checked, so nothing is due
    body, status = entry.run_weekly_pipeline(None)
    assert status == 200


def test_pdf_browser_cannot_reach_the_network(session, report_id, monkeypatch):
    # find.md #24: report text comes from an AI reading third-party pages. Even if markup ever
    # slipped through, the PDF's Chromium must not fetch anything from the network.
    pytest.importorskip("playwright")
    import http.server

    from backend.report import pdf_renderer

    hits = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - http.server's naming
            hits.append(self.path)
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}"
    monkeypatch.setattr(pdf_renderer, "render_report_html",
                        lambda *a: f'<html><body><img src="{url}/tracker.png"><p>hi</p></body></html>')
    try:
        pdf = pdf_renderer.render_report_pdf(session, session.get(Report, report_id))
    except Exception as exc:
        if "Executable doesn't exist" in str(exc):
            pytest.skip("Playwright Chromium not installed")
        raise
    finally:
        server.shutdown()
    assert pdf.startswith(b"%PDF")
    assert hits == []


def test_chat_can_be_switched_off(report_id, company, fake_chat, asker, monkeypatch):
    # find.md #38
    monkeypatch.setenv("CHAT_ENABLED", "false")
    for path in (f"/chat/report/{report_id}", f"/chat/company/{company}"):
        response = client.post(path, json={"question": "hi", "user_id": str(asker)})
        assert response.status_code == 503
        assert "turned off" in response.json()["detail"]


def test_health_fails_when_the_database_is_behind_the_code(monkeypatch):
    # Deployed before infra/sql/schema.sql was applied: most features would error, so /health
    # must say so loudly (a failing check), not "ok" with a note nobody reads.
    monkeypatch.setattr(main, "_schema_problems", ["competitors.ticker_auto"])
    response = client.get("/health")
    assert response.status_code == 503
    assert response.json() == {"status": "schema_behind", "schema_problems": ["competitors.ticker_auto"]}
