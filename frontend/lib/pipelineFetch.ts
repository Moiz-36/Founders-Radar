// Shared by every app/api/* route that proxies to the FastAPI pipeline (PIPELINE_API_BASE_URL).
// Adds the shared-secret header the backend's require_shared_secret middleware checks
// (backend/main.py) once PIPELINE_SHARED_SECRET is set — unset (local dev), this is a no-op,
// matching the backend's own no-op-when-unset behavior.
export function pipelineHeaders(extra?: Record<string, string>): Record<string, string> {
  const secret = process.env.PIPELINE_SHARED_SECRET;
  return {
    ...extra,
    ...(secret ? { "x-pipeline-secret": secret } : {}),
  };
}

// Turns a failed pipeline response into this route's response. A 404 (e.g. a competitor
// deleted while its refresh ran, find.md #33) and a 503 (a missing setting) keep their status
// and the backend's reason; anything else is a 502 with `fallback` as the message.
export async function pipelineErrorResponse(response: Response, fallback: string): Promise<Response> {
  if (response.status === 404 || response.status === 503 || response.status === 429) {
    const detail = (await response.json().catch(() => ({}))).detail;
    return Response.json({ error: typeof detail === "string" ? detail : fallback }, { status: response.status });
  }
  return Response.json({ error: fallback }, { status: 502 });
}
