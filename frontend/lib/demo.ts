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

// The "Try the demo" flow: the backend gets a one-time sign-in token from Supabase's admin API,
// and `verify` exchanges it for a normal session cookie. No demo password exists anywhere.
export async function startDemoSession(deps: {
  ip: string;
  limiter: ReturnType<typeof createIpLimiter>;
  fetchToken: () => Promise<string | null>;
  verify: (tokenHash: string) => Promise<{ error: unknown }>;
}): Promise<DemoSessionResult> {
  if (!deps.limiter.allow(deps.ip)) return { ok: false, status: 429 };
  const tokenHash = await deps.fetchToken().catch(() => null);
  if (!tokenHash) return { ok: false, status: 503 };
  const { error } = await deps.verify(tokenHash);
  return error ? { ok: false, status: 503 } : { ok: true };
}
