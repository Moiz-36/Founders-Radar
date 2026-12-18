import { describe, expect, it, vi } from "vitest";
import {
  classifyTokenResponse,
  createDemoStatusCache,
  createIpLimiter,
  DEMO_WARMUP_ATTEMPTS,
  loadIsDemo,
  nextDemoStep,
  parseDemoAttempt,
  rejectIfDemo,
  startDemoSession,
  type TokenResult,
} from "./demo";

const token = (hash: string): TokenResult => ({ kind: "token", hash });
const failed: TokenResult = { kind: "failed" };

// A stand-in for the Supabase client: the signed-in user, and their profile row.
function fakeSupabase(user: { id: string } | null, isDemo: boolean | null) {
  return {
    auth: { getUser: async () => ({ data: { user } }) },
    from: () => ({
      select: () => ({
        eq: () => ({ maybeSingle: async () => ({ data: isDemo === null ? null : { is_demo: isDemo } }) }),
      }),
    }),
  };
}

describe("rejectIfDemo", () => {
  it("refuses the demo account with 403", async () => {
    const res = await rejectIfDemo(fakeSupabase({ id: "u" }, true));
    expect(res?.status).toBe(403);
    expect((await res!.json()).error).toMatch(/demo/i);
  });

  it("lets everyone else through", async () => {
    expect(await rejectIfDemo(fakeSupabase({ id: "u" }, false))).toBeNull();
    expect(await rejectIfDemo(fakeSupabase({ id: "u" }, null))).toBeNull();
    expect(await rejectIfDemo(fakeSupabase(null, null))).toBeNull(); // the route's own login check handles this
  });
});

describe("loadIsDemo", () => {
  it("is true only for the demo profile", async () => {
    expect(await loadIsDemo(fakeSupabase({ id: "u" }, true))).toBe(true);
    expect(await loadIsDemo(fakeSupabase({ id: "u" }, false))).toBe(false);
    expect(await loadIsDemo(fakeSupabase(null, null))).toBe(false);
  });
});

describe("createIpLimiter", () => {
  it("allows a few sign-ins per address per window", () => {
    const limiter = createIpLimiter(2, 60_000);
    expect([limiter.allow("1.1.1.1", 0), limiter.allow("1.1.1.1", 1), limiter.allow("1.1.1.1", 2)]).toEqual([true, true, false]);
    expect(limiter.allow("2.2.2.2", 3)).toBe(true); // another visitor
    expect(limiter.allow("1.1.1.1", 60_001)).toBe(true); // the window has passed
  });
});

describe("startDemoSession", () => {
  const ok = { fetchToken: vi.fn(async () => token("hash-1")), verify: vi.fn(async () => ({ error: null })) };

  it("exchanges the backend's one-time token for a session", async () => {
    const result = await startDemoSession({ ...ok, ip: "1.1.1.1", limiter: createIpLimiter(5, 60_000) });
    expect(result).toEqual({ ok: true });
    expect(ok.verify).toHaveBeenCalledWith("hash-1");
  });

  it("refuses too many sign-ins from one address", async () => {
    const limiter = createIpLimiter(1, 60_000);
    await startDemoSession({ ...ok, ip: "9.9.9.9", limiter });
    expect(await startDemoSession({ ...ok, ip: "9.9.9.9", limiter })).toEqual({ ok: false, reason: "busy" });
  });

  it("reports a real failure when the backend answers with an error or Supabase refuses", async () => {
    const limiter = createIpLimiter(9, 60_000);
    const noToken = { fetchToken: async () => failed, verify: ok.verify };
    expect(await startDemoSession({ ...noToken, ip: "a", limiter })).toEqual({ ok: false, reason: "failed" });
    const badVerify = { fetchToken: ok.fetchToken, verify: async () => ({ error: { message: "expired" } }) };
    expect(await startDemoSession({ ...badVerify, ip: "b", limiter })).toEqual({ ok: false, reason: "failed" });
  });
});

describe("startDemoSession with simultaneous visitors", () => {
  // Supabase keeps one pending sign-in token per user, so when two
  // visitors click "Try the demo" at once, the second token replaces the first and the first
  // visitor's verify fails ("Email link is invalid or has expired").
  it("gets a fresh token and tries again when Supabase rejects the first", async () => {
    const tokens = ["replaced", "fresh"];
    const fetchToken = vi.fn(async () => token(tokens.shift()!));
    const verify = vi.fn(async (hash: string) => ({ error: hash === "replaced" ? { message: "expired" } : null }));
    const result = await startDemoSession({ ip: "r1", limiter: createIpLimiter(5, 60_000), fetchToken, verify });
    expect(result).toEqual({ ok: true });
    expect(verify).toHaveBeenLastCalledWith("fresh");
  });

  it("stops after a few attempts and counts as one sign-in for the address limit", async () => {
    const verify = vi.fn(async () => ({ error: { message: "expired" } }));
    const limiter = createIpLimiter(1, 60_000);
    const result = await startDemoSession({ ip: "r2", limiter, fetchToken: async () => token("t"), verify });
    expect(result).toEqual({ ok: false, reason: "failed" });
    expect(verify).toHaveBeenCalledTimes(3);
  });
});

describe("startDemoSession time limit", () => {
  it("treats a backend that doesn't answer in time as still waking up, not as broken", async () => {
    let aborted = false;
    const fetchToken = (signal: AbortSignal) =>
      new Promise<TokenResult>((resolve) => {
        signal.addEventListener("abort", () => {
          aborted = true;
          resolve(failed);
        });
      });
    const result = await startDemoSession({
      ip: "slow",
      limiter: createIpLimiter(5, 60_000),
      fetchToken,
      verify: async () => ({ error: null }),
      timeoutMs: 20,
    });
    expect(result).toEqual({ ok: false, reason: "warming" });
    expect(aborted).toBe(true); // the request itself is cancelled, not left running
  });

  it("treats a backend still starting up or unreachable as waking up", async () => {
    const limiter = createIpLimiter(9, 60_000);
    const verify = vi.fn(async () => ({ error: null }));
    const starting = await startDemoSession({ ip: "w1", limiter, verify, fetchToken: async () => ({ kind: "warming" }) });
    expect(starting).toEqual({ ok: false, reason: "warming" });
    const unreachable = await startDemoSession({
      ip: "w2",
      limiter,
      verify,
      fetchToken: async () => {
        throw new TypeError("fetch failed");
      },
    });
    expect(unreachable).toEqual({ ok: false, reason: "warming" });
    expect(verify).not.toHaveBeenCalled();
  });
});

describe("classifyTokenResponse", () => {
  it("reads the one-time token from a good answer", async () => {
    expect(await classifyTokenResponse(Response.json({ token_hash: "abc" }))).toEqual(token("abc"));
  });

  it("counts the gateway answers Cloud Run gives while an instance starts as waking up", async () => {
    for (const status of [502, 503, 504]) {
      expect(await classifyTokenResponse(new Response("", { status }))).toEqual({ kind: "warming" });
    }
  });

  it("counts any other error, or an answer without a token, as a real failure", async () => {
    expect(await classifyTokenResponse(new Response("", { status: 500 }))).toEqual(failed);
    expect(await classifyTokenResponse(new Response("", { status: 403 }))).toEqual(failed);
    expect(await classifyTokenResponse(Response.json({}))).toEqual(failed);
  });
});

describe("nextDemoStep", () => {
  it("opens the dashboard on success", () => {
    expect(nextDemoStep({ ok: true }, 1)).toBe("/dashboard");
  });

  it("sends a waking-up backend to the waiting page, counting the attempts", () => {
    expect(nextDemoStep({ ok: false, reason: "warming" }, 1)).toBe("/demo/starting?attempt=2");
    expect(nextDemoStep({ ok: false, reason: "warming" }, 3)).toBe("/demo/starting?attempt=4");
  });

  it("stops waiting and reports an error once the backend has had long enough", () => {
    expect(nextDemoStep({ ok: false, reason: "warming" }, DEMO_WARMUP_ATTEMPTS)).toBe("/login?demo=unavailable");
  });

  it("reports real failures and the address limit straight away", () => {
    expect(nextDemoStep({ ok: false, reason: "failed" }, 1)).toBe("/login?demo=unavailable");
    expect(nextDemoStep({ ok: false, reason: "busy" }, 1)).toBe("/login?demo=busy");
  });
});

describe("parseDemoAttempt", () => {
  it("accepts only attempt numbers in range, defaulting to the first", () => {
    expect(parseDemoAttempt(null)).toBe(1);
    expect(parseDemoAttempt("3")).toBe(3);
    expect(parseDemoAttempt("0")).toBe(1);
    expect(parseDemoAttempt("abc")).toBe(1);
    expect(parseDemoAttempt("2.5")).toBe(1);
    expect(parseDemoAttempt("999")).toBe(DEMO_WARMUP_ATTEMPTS);
  });
});

describe("createDemoStatusCache", () => {
  // A client whose signed-in user can change without a page reload (sign out of the demo, then
  // sign in to a real account on /login).
  function switchingClient(profiles: Record<string, boolean>) {
    const state = { userId: "demo-user" as string | null, profileReads: 0 };
    const client = {
      auth: {
        getSession: async () => ({ data: { session: state.userId ? { user: { id: state.userId } } : null } }),
        getUser: async () => ({ data: { user: state.userId ? { id: state.userId } : null } }),
      },
      from: () => ({
        select: () => ({
          eq: (_c: string, id: string) => ({
            maybeSingle: async () => {
              state.profileReads++;
              return { data: { is_demo: profiles[id] ?? false } };
            },
          }),
        }),
      }),
    };
    return { client, state };
  }

  it("answers for whoever is signed in now, not whoever was signed in first", async () => {
    const { client, state } = switchingClient({ "demo-user": true, "real-user": false });
    const cache = createDemoStatusCache();
    expect(await cache.get(client)).toBe(true);
    state.userId = "real-user";
    expect(await cache.get(client)).toBe(false);
    state.userId = null;
    expect(await cache.get(client)).toBe(false);
  });

  it("looks each user up only once", async () => {
    const { client, state } = switchingClient({ "demo-user": true });
    const cache = createDemoStatusCache();
    await Promise.all([cache.get(client), cache.get(client), cache.get(client)]);
    expect(state.profileReads).toBe(1);
  });
});
