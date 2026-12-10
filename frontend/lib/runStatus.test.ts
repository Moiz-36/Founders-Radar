import { describe, expect, it } from "vitest";
import { isActiveRun } from "@/lib/runStatus";

const NOW = Date.parse("2026-12-10T12:00:00Z");
const minutesAgo = (m: number) => new Date(NOW - m * 60_000).toISOString();

describe("isActiveRun (must match backend/main.py claim_run)", () => {
  it("treats a long run that is still sending heartbeats as running", () => {
    // find.md #17: a slow run passed 45 minutes and the page said it had failed.
    expect(isActiveRun({ run_status: "running", run_started_at: minutesAgo(120), run_heartbeat_at: minutesAgo(1) }, NOW)).toBe(true);
  });

  it("treats a run with no heartbeat for 5 minutes as dead", () => {
    // find.md #16: a dead run blocked "Run now" for 45 minutes.
    expect(isActiveRun({ run_status: "running", run_started_at: minutesAgo(10), run_heartbeat_at: minutesAgo(6) }, NOW)).toBe(false);
  });

  it("falls back to the start time for runs from before heartbeats existed", () => {
    expect(isActiveRun({ run_status: "running", run_started_at: minutesAgo(2), run_heartbeat_at: null }, NOW)).toBe(true);
    expect(isActiveRun({ run_status: "running", run_started_at: minutesAgo(30), run_heartbeat_at: null }, NOW)).toBe(false);
  });

  it("is never active when the run has finished", () => {
    expect(isActiveRun({ run_status: "done", run_started_at: minutesAgo(1), run_heartbeat_at: minutesAgo(0) }, NOW)).toBe(false);
    expect(isActiveRun({ run_status: null, run_started_at: null, run_heartbeat_at: null }, NOW)).toBe(false);
  });
});
