// Demo mode (find.md section 8): one shared, read-only account, marked profiles.is_demo.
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

type DemoSessionResult = { ok: true } | { ok: false; status: 429 | 503 };

const DEMO_SIGN_IN_ATTEMPTS = 3;

// The "Try the demo" flow: the backend gets a one-time sign-in token from Supabase's admin API,
// and `verify` exchanges it for a normal session cookie. No demo password exists anywhere.
// A backend that doesn't answer within timeoutMs (e.g. a slow cold start) is given up on and
// the request cancelled, so the visitor gets "try again" instead of a hung page.
export async function startDemoSession(deps: {
  ip: string;
  limiter: ReturnType<typeof createIpLimiter>;
  fetchToken: (signal: AbortSignal) => Promise<string | null>;
  verify: (tokenHash: string) => Promise<{ error: unknown }>;
  timeoutMs?: number;
}): Promise<DemoSessionResult> {
  if (!deps.limiter.allow(deps.ip)) return { ok: false, status: 429 };
  // Supabase keeps one pending sign-in token per user: when two visitors start the demo at once,
  // the later token replaces the earlier one and its verify fails. A fresh token, after a short
  // random pause so the two visitors don't collide again, almost always succeeds.
  for (let attempt = 1; attempt <= DEMO_SIGN_IN_ATTEMPTS; attempt++) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), deps.timeoutMs ?? 20_000);
    const tokenHash = await deps
      .fetchToken(controller.signal)
      .catch(() => null)
      .finally(() => clearTimeout(timer));
    if (controller.signal.aborted || !tokenHash) return { ok: false, status: 503 };
    const { error } = await deps.verify(tokenHash);
    if (!error) return { ok: true };
    if (attempt < DEMO_SIGN_IN_ATTEMPTS) await new Promise((r) => setTimeout(r, 50 + Math.random() * 200));
  }
  return { ok: false, status: 503 };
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
