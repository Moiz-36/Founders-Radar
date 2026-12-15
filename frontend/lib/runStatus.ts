import type { RunStatus } from "@/lib/types";

// Matches backend/main.py's RUN_STALE_AFTER: a run writes a heartbeat every minute while it's
// alive, and one with no heartbeat for this long has died (its instance was shut down).
export const RUN_STALE_AFTER_MS = 5 * 60 * 1000;

export interface RunState {
  run_status: RunStatus | null | undefined;
  run_started_at: string | null | undefined;
  run_heartbeat_at?: string | null;
}

export function isActiveRun(run: RunState, now: number = Date.now()): boolean {
  if (run.run_status !== "running") return false;
  const lastSign = run.run_heartbeat_at ?? run.run_started_at;
  if (!lastSign) return false;
  return now - new Date(lastSign).getTime() < RUN_STALE_AFTER_MS;
}
