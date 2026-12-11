import { describe, expect, it } from "vitest";
import { pipelineErrorResponse } from "./pipelineFetch";

describe("pipelineErrorResponse", () => {
  it("passes a backend 404 through, so a competitor deleted meanwhile isn't 'extraction failed'", async () => {
    const res = await pipelineErrorResponse(new Response(JSON.stringify({ detail: "Competitor not found" }), { status: 404 }), "Price extraction failed");
    expect(res.status).toBe(404);
    expect(await res.json()).toEqual({ error: "Competitor not found" });
  });

  it("passes a 503 through with the backend's reason", async () => {
    const res = await pipelineErrorResponse(new Response(JSON.stringify({ detail: "Web search is not configured" }), { status: 503 }), "x");
    expect(res.status).toBe(503);
    expect(await res.json()).toEqual({ error: "Web search is not configured" });
  });

  it("turns anything else into a 502 with the given message", async () => {
    const res = await pipelineErrorResponse(new Response("boom", { status: 500 }), "Price extraction failed");
    expect(res.status).toBe(502);
    expect(await res.json()).toEqual({ error: "Price extraction failed" });
  });
});
