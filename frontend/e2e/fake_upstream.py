"""One local HTTP server that stands in for everything the backend calls outside the app during
the end-to-end tests (find.md section 6): Groq (OpenAI-compatible chat completions, JSON mode
and streaming), Tavily search, Yahoo's chart endpoint, HN Algolia search, and a few fixture
competitor websites. No real AI or search call is made, so the tests are free and repeatable.

Answers are deterministic and built from the request, so the backend's own checks still run
on them: the analyst fake quotes the page it was given, so the grounding validator passes.

Tests steer it through /__control/*:
  POST /__control/reset           restore default pages, clear the call log and failures
  POST /__control/page            {"path": "/sites/acme/pricing", "body": "<html>..."}
  POST /__control/fail            {"kind": "chat", "match": "text", "status": 429, "times": 1}
                                  (only calls whose messages contain "match" fail, so tests
                                  running in parallel don't hit each other's failures)
  GET  /__control/calls           every LLM call so far: [{"kind", "messages"}]

Run: python fake_upstream.py [port]   (default 8765; fixture sites on the next three ports)
"""

import json
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8765
BASE = f"http://127.0.0.1:{PORT}"


def _page(title: str, body: str) -> str:
    return f"<html><head><title>{title}</title><meta name=\"description\" content=\"{title}\"></head><body>{body}</body></html>"


SITES = {
    "northstar": {"name": "Northstar", "about": "Northstar sells project planning boards for small software teams."},
    "acme": {"name": "Acme Boards", "about": "Acme Boards sells kanban boards for software teams."},
    "zenta": {"name": "Zenta Plan", "about": "Zenta Plan sells roadmap planning software for product teams."},
}
# Each fixture site gets its own port, so each has its own "domain": discovery drops results on
# the tracked company's own domain, which would otherwise be every result.
SITE_PORTS = {slug: PORT + 1 + i for i, slug in enumerate(SITES)}


def site_url(slug: str) -> str:
    """Base URL of a fixture site, e.g. http://127.0.0.1:8766/sites/acme"""
    return f"http://127.0.0.1:{SITE_PORTS[slug]}/sites/{slug}"


def default_pages() -> dict[str, str]:
    pages = {"/robots.txt": "User-agent: *\nAllow: /\n"}
    for slug, site in SITES.items():
        name = site["name"]
        pages[f"/sites/{slug}/"] = _page(name, f"<h1>{name}</h1><p>{site['about']}</p>")
        pages[f"/sites/{slug}/pricing"] = _page(
            f"{name} pricing",
            f"<h1>{name} pricing</h1>"
            "<div>Starter plan: $9 per seat per month.</div>"
            "<div>Pro plan: $29 per seat per month.</div>"
            "<div>Enterprise plan: contact sales.</div>",
        )
        pages[f"/sites/{slug}/changelog"] = _page(
            f"{name} changelog",
            f"<h1>{name} changelog</h1><p>Released timeline view for planning boards.</p>",
        )
        pages[f"/sites/{slug}/funding"] = _page(
            f"{name} raises Series A",
            f"<p>{name} raised a Series A of $12,000,000 in March 2025 led by Example Ventures.</p>",
        )
    return pages


_lock = threading.Lock()
_pages = default_pages()
_calls: list[dict] = []
_failures: list[dict] = []  # {"kind", "match", "status", "times"}


def _site_for(text: str) -> str | None:
    for slug, site in SITES.items():
        if site["name"].lower() in text.lower():
            return slug
    return None


# --- Groq ---------------------------------------------------------------------------------

def _kind(system: str, stream: bool) -> str:
    if stream:
        return "chat"
    checks = [
        ("work out what it sells", "profile"),
        ("direct competitors", "competitors"),
        ("specific pages on a", "sources"),
        ("funding history", "funding"),
        ("pricing analyst", "pricing"),
        ("executive summary", "summary"),
        ("FIRST time", "baseline"),
        ("old and new", "change"),
    ]
    for needle, kind in checks:
        if needle in system:
            return kind
    return "unknown"


def _fenced(user: str, label: str) -> str:
    """The text inside the untrusted fence that follows `label` in the user message."""
    match = re.search(re.escape(label) + r"\s*<untrusted_web_content>\n(.*?)\n</untrusted_web_content>", user, re.S)
    return match.group(1) if match else ""


def _answer(kind: str, user: str) -> dict:
    if kind == "profile":
        return {"description": "Project planning boards for software teams.", "category": "project planning",
                "search_queries": ["project planning software"]}
    if kind == "competitors":
        named = _site_for(user.split("\n", 1)[0]) or ""
        return {"competitors": [
            {"name": site["name"], "website": f"{site_url(slug)}/", "confidence": "high" if slug == "acme" else "medium"}
            for slug, site in SITES.items() if slug not in ("northstar", named)
        ]}
    if kind == "sources":
        slug = _site_for(user.split("\n", 1)[0])
        if not slug:
            return {"pricing": None, "feature": None, "job_posting": None, "review": None}
        return {"pricing": f"{site_url(slug)}/pricing", "feature": f"{site_url(slug)}/changelog",
                "job_posting": None, "review": None}
    if kind == "funding":
        urls = re.findall(r"\((http[^)]+/funding)\)", user)
        if not urls:
            return {"rounds": [], "ticker": None}
        return {"rounds": [{"round": "Series A", "announced_on": "2025-03-01", "amount_usd": 12000000,
                            "valuation_usd": None, "investors": "Example Ventures", "source_url": urls[0]}],
                "ticker": None}
    if kind == "pricing":
        plans = [{"plan": name.title(), "price": float(price) if price else None, "currency": "USD" if price else None,
                  "billing_period": "month" if price else None, "unit": "seat" if price else None}
                 for name, price in re.findall(r"(\w+) plan: (?:\$(\d+)|contact sales)", user, re.I)]
        return {"plans": plans}
    if kind in ("baseline", "change"):
        content = _fenced(user, "NEW CONTENT:" if kind == "change" else "CURRENT CONTENT:")
        if kind == "change":
            regions = _fenced(user, "CHANGED REGIONS:")
            new_lines = [line[5:] for line in regions.splitlines() if line.startswith("NEW: ") and line[5:] != "(removed)"]
            content = " ".join(new_lines) or content
        words = content.split()[:14]
        claim = " ".join(words) or "page content"
        priced = "$" in content
        return {"what_changed": claim, "why_it_matters": "Fake analyst: worth a look.",
                "suggested_response": None, "significance": "high" if priced else "medium"}
    if kind == "summary":
        count = user.count("\n- ") + (1 if user.startswith("- ") else 0)
        return {"headline": f"E2E headline: {count} signals",
                "executive_summary": "Fake summary written by the end-to-end test server."}
    return {}


def _chat_answer(messages: list[dict]) -> str:
    question = next((m["content"] for m in reversed(messages) if m["role"] == "user"), "")
    return f"Fake answer to: {question[:80]}"


# --- HTTP ---------------------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args) -> None:  # keep test output readable
        pass

    def handle(self) -> None:
        try:
            super().handle()
        except ConnectionError:  # a client (Chromium, requests) hung up early; not a test failure
            pass

    def _send(self, status: int, body: bytes | str, content_type: str = "application/json") -> None:
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _json(self, status: int, payload: object) -> None:
        self._send(status, json.dumps(payload))

    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        return json.loads(raw) if raw else {}

    def do_GET(self) -> None:
        url = urlparse(self.path)
        if url.path == "/__control/calls":
            with _lock:
                return self._json(200, list(_calls))
        if url.path.startswith("/yahoo/"):
            return self._yahoo(url.path.rsplit("/", 1)[-1])
        if url.path == "/hn":
            return self._json(200, {"hits": []})
        with _lock:
            page = _pages.get(url.path)
        if page is None:
            return self._send(404, "not found", "text/plain")
        return self._send(200, page, "text/plain" if url.path.endswith(".txt") else "text/html; charset=utf-8")

    def do_HEAD(self) -> None:
        self.send_response(200 if urlparse(self.path).path in _pages else 404)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_POST(self) -> None:
        global _pages
        url = urlparse(self.path)
        body = self._body()
        if url.path == "/__control/reset":
            with _lock:
                _pages = default_pages()
                _calls.clear()
                _failures.clear()
            return self._json(200, {"ok": True})
        if url.path == "/__control/page":
            with _lock:
                _pages[body["path"]] = body["body"]
            return self._json(200, {"ok": True})
        if url.path == "/__control/fail":
            with _lock:
                _failures.append({"kind": body["kind"], "match": str(body.get("match", "")),
                                  "status": int(body.get("status", 500)), "times": int(body.get("times", 1))})
            return self._json(200, {"ok": True})
        if url.path == "/tavily":
            return self._tavily(body)
        if url.path == "/groq/chat/completions":
            return self._groq(body)
        return self._send(404, "not found", "text/plain")

    def _tavily(self, body: dict) -> None:
        query = str(body.get("query", ""))
        slug = _site_for(query)
        results = []
        if "funding" in query.lower() and slug:
            results.append({"title": f"{SITES[slug]['name']} raises Series A", "url": f"{site_url(slug)}/funding",
                            "content": f"{SITES[slug]['name']} raised a Series A of $12,000,000."})
        elif "competitors" in query.lower() or "alternatives" in query.lower() or "software" in query.lower():
            results = [{"title": f"{site['name']} - {site['about']}", "url": f"{site_url(s)}/", "content": site["about"]}
                       for s, site in SITES.items() if s != "northstar"]
        elif slug:
            results.append({"title": f"{SITES[slug]['name']} pricing", "url": f"{site_url(slug)}/pricing",
                            "content": "Plans and pricing."})
        return self._json(200, {"results": results})

    def _groq(self, body: dict) -> None:
        messages = body.get("messages") or []
        system = next((m["content"] for m in messages if m["role"] == "system"), "")
        user = next((m["content"] for m in reversed(messages) if m["role"] == "user"), "")
        stream = bool(body.get("stream"))
        kind = _kind(system, stream)
        with _lock:
            _calls.append({"kind": kind, "messages": messages})
            status = None
            text = json.dumps(messages)
            for failure in _failures:
                if failure["kind"] == kind and failure["times"] > 0 and failure["match"] in text:
                    failure["times"] -= 1
                    status = failure["status"]
                    break
        if status:
            headers_error = {"error": {"message": "Rate limit reached. Please try again in 30s.", "type": "tokens"}}
            self.send_response(status)
            payload = json.dumps(headers_error).encode()
            self.send_header("Content-Type", "application/json")
            if status == 429:
                self.send_header("retry-after", "30")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        if stream:
            return self._stream(_chat_answer(messages))
        content = json.dumps(_answer(kind, user))
        return self._json(200, {
            "id": "fake", "object": "chat.completion", "created": int(time.time()), "model": body.get("model"),
            "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": content}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        })

    def _stream(self, text: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        for i in range(0, len(text), 12):
            chunk = {"id": "fake", "object": "chat.completion.chunk", "created": int(time.time()), "model": "fake",
                     "choices": [{"index": 0, "delta": {"content": text[i:i + 12]}, "finish_reason": None}]}
            self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
            self.wfile.flush()
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()
        self.close_connection = True

    def _yahoo(self, ticker: str) -> None:
        if ticker.upper() != "ACME":
            return self._json(404, {"chart": {"result": None, "error": {"description": "No data found"}}})
        start = int(time.time()) - 30 * 86400
        stamps = [start + i * 86400 for i in range(30)]
        closes = [100 + i for i in range(30)]
        return self._json(200, {"chart": {"result": [{"meta": {"currency": "USD"}, "timestamp": stamps,
                                                       "indicators": {"quote": [{"close": closes}]}}], "error": None}})


if __name__ == "__main__":
    for port in SITE_PORTS.values():
        threading.Thread(target=ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever, daemon=True).start()
    print(f"fake upstream listening on {BASE}, fixture sites on ports {sorted(SITE_PORTS.values())}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
