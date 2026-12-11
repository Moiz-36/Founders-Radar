// Per-user hourly limits on expensive actions (find.md #25). The database function
// record_action() (infra/sql/schema.sql) checks the signed-in user's count for the last hour
// and records the action in audit_events in one step. Call it after the route's own
// login/ownership check and before calling the pipeline.

export type LimitedAction = "discover_competitors" | "discover_sources" | "funding" | "prices" | "run";

interface RpcClient {
  rpc: (fn: string, args: Record<string, unknown>) => PromiseLike<{ data: unknown; error: unknown }>;
}

// Returns null to go ahead, or the response to send instead.
export async function limitAction(supabase: RpcClient, action: LimitedAction, subjectId?: string): Promise<Response | null> {
  const { data, error } = await supabase.rpc("record_action", { p_action: action, p_subject: subjectId ?? null });
  if (error) {
    // Fail closed: without the check, these routes would allow unlimited paid calls. The usual
    // cause is infra/sql/schema.sql not yet applied in Supabase.
    console.error("record_action failed", error);
    return Response.json({ error: "Usage limits can't be checked right now. Please try again later." }, { status: 503 });
  }
  if (data !== true) {
    return Response.json(
      { error: "You've done this many times in the last hour. Please try again later." },
      { status: 429 }
    );
  }
  return null;
}
