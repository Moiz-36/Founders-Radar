// Demo mode: one shared, read-only account, marked profiles.is_demo.
// Writes are refused three times over: the buttons are disabled (useIsDemo), the API routes
// answer 403 (rejectIfDemo), and the database's access rules refuse them (infra/sql/schema.sql).

interface DemoCheckClient {
  auth: { getUser: () => PromiseLike<{ data: { user: { id: string } | null } }> };
  from: (table: string) => {
    select: (columns: string) => {
      eq: (column: string, value: string) => { maybeSingle: () => PromiseLike<{ data: unknown }> };
    };
  };
}

// Takes any Supabase client (its generic types are too deep to match structurally).
export async function loadIsDemo(client: unknown): Promise<boolean> {
  const supabase = client as DemoCheckClient;
  const {
    data: { user },
  } = await supabase.auth.getUser();
  if (!user) return false;
  const { data } = await supabase.from("profiles").select("is_demo").eq("id", user.id).maybeSingle();
  return (data as { is_demo?: boolean } | null)?.is_demo === true;
}

// For app/api/* routes that change data or cost money. Returns the response to send, or null.
export async function rejectIfDemo(supabase: unknown): Promise<Response | null> {
  if (!(await loadIsDemo(supabase))) return null;
  return Response.json(
    { error: "This is disabled in the demo. Sign up to track your own competitors." },
    { status: 403 }
  );
}

// Best-effort limit on demo sign-ins per IP address. In memory, so per server instance: it stops
// a single client hammering the route, not a distributed flood.
export function createIpLimiter(max: number, windowMs: number) {
  const hits = new Map<string, number[]>();
  return {
    allow(ip: string, now: number = Date.now()): boolean {
      const recent = (hits.get(ip) ?? []).filter((t) => now - t < windowMs);
      if (recent.length >= max) {
        hits.set(ip, recent);
        return false;
      }
      recent.push(now);
      hits.set(ip, recent);
      if (hits.size > 10_000) hits.delete(hits.keys().next().value as string); // bounded memory
      return true;
    },
  };
}

// What asking the backend for a sign-in token produced. "warming" means the backend is still
// starting (Cloud Run scales to zero, so the first visitor after a quiet spell waits for it);
// "failed" means it answered with a real error.
export type TokenResult = { kind: "token"; hash: string } | { kind: "warming" } | { kind: "failed" };

export type DemoSessionResult = { ok: true } | { ok: false; reason: "busy" | "warming" | "failed" };

const DEMO_SIGN_IN_ATTEMPTS = 3;

// Tries of the sign-in while the backend starts, the first click included. With a 15s wait
// per try, about a minute and a quarter before a slow start is reported as an error.
export const DEMO_WARMUP_ATTEMPTS = 5;

// Cloud Run answers 502/503/504 itself while no instance is ready yet; any other error, or an
// answer without a token, comes from the backend and is a real failure.
export async function classifyTokenResponse(res: Response): Promise<TokenResult> {
  if ([502, 503, 504].includes(res.status)) return { kind: "warming" };
  if (!res.ok) return { kind: "failed" };
  const hash = ((await res.json().catch(() => ({}))) as { token_hash?: string }).token_hash;
  return hash ? { kind: "token", hash } : { kind: "failed" };
}

// The "Try the demo" flow: the backend gets a one-time sign-in token from Supabase's admin API,
// and `verify` exchanges it for a normal session cookie. No demo password exists anywhere.
// A backend that doesn't answer within timeoutMs, or can't be reached, is taken to be starting
// up: the request is cancelled and the visitor is sent to a page that waits and tries again.
export async function startDemoSession(deps: {
  ip: string;
  limiter: ReturnType<typeof createIpLimiter>;
  fetchToken: (signal: AbortSignal) => Promise<TokenResult>;
  verify: (tokenHash: string) => Promise<{ error: unknown }>;
  timeoutMs?: number;
}): Promise<DemoSessionResult> {
  if (!deps.limiter.allow(deps.ip)) return { ok: false, reason: "busy" };
  // Supabase keeps one pending sign-in token per user: when two visitors start the demo at once,
  // the later token replaces the earlier one and its verify fails. A fresh token, after a short
  // random pause so the two visitors don't collide again, almost always succeeds.
  for (let attempt = 1; attempt <= DEMO_SIGN_IN_ATTEMPTS; attempt++) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), deps.timeoutMs ?? 15_000);
    const result = await deps
      .fetchToken(controller.signal)
      .catch((): TokenResult => ({ kind: "warming" }))
      .finally(() => clearTimeout(timer));
    if (controller.signal.aborted || result.kind === "warming") return { ok: false, reason: "warming" };
    if (result.kind === "failed") return { ok: false, reason: "failed" };
    const { error } = await deps.verify(result.hash);
    if (!error) return { ok: true };
    if (attempt < DEMO_SIGN_IN_ATTEMPTS) await new Promise((r) => setTimeout(r, 50 + Math.random() * 200));
  }
  return { ok: false, reason: "failed" };
}

// Where the sign-in sends the visitor next. `attempt` counts tries while the backend starts.
export function nextDemoStep(result: DemoSessionResult, attempt: number): string {
  if (result.ok) return "/dashboard";
  if (result.reason === "busy") return "/login?demo=busy";
  if (result.reason === "warming" && attempt < DEMO_WARMUP_ATTEMPTS) return `/demo/starting?attempt=${attempt + 1}`;
  return "/login?demo=unavailable";
}

export function parseDemoAttempt(value: string | null | undefined): number {
  if (!value || !/^\d+$/.test(value)) return 1;
  return Math.min(Math.max(Number(value), 1), DEMO_WARMUP_ATTEMPTS);
}

interface SessionClient {
  auth: { getSession: () => PromiseLike<{ data: { session: { user: { id: string } } | null } }> };
}

// Whether the signed-in user is the demo, remembered per user id. Keyed by user, not page load:
// a visitor who leaves the demo and signs in to their own account without a full reload must
// not keep seeing the demo banner and disabled buttons.
export function createDemoStatusCache() {
  const byUser = new Map<string, Promise<boolean>>();
  return {
    async get(client: unknown): Promise<boolean> {
      const { data } = await (client as SessionClient).auth.getSession();
      const userId = data.session?.user.id;
      if (!userId) return false;
      let status = byUser.get(userId);
      if (!status) {
        status = loadIsDemo(client).catch(() => {
          byUser.delete(userId); // a failed lookup is retried next time
          return false;
        });
        byUser.set(userId, status);
      }
      return status;
    },
    clear() {
      byUser.clear();
    },
  };
}
