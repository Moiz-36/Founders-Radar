import { describe, expect, it, vi } from "vitest";
import { createDemoStatusCache, createIpLimiter, loadIsDemo, rejectIfDemo, startDemoSession } from "./demo";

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
  const ok = { fetchToken: vi.fn(async () => "hash-1"), verify: vi.fn(async () => ({ error: null })) };

  it("exchanges the backend's one-time token for a session", async () => {
    const result = await startDemoSession({ ...ok, ip: "1.1.1.1", limiter: createIpLimiter(5, 60_000) });
    expect(result).toEqual({ ok: true });
    expect(ok.verify).toHaveBeenCalledWith("hash-1");
  });

  it("refuses too many sign-ins from one address", async () => {
    const limiter = createIpLimiter(1, 60_000);
    await startDemoSession({ ...ok, ip: "9.9.9.9", limiter });
    expect(await startDemoSession({ ...ok, ip: "9.9.9.9", limiter })).toEqual({ ok: false, status: 429 });
  });

  it("reports the demo as unavailable when the backend or Supabase fails", async () => {
    const limiter = createIpLimiter(9, 60_000);
    const noToken = { fetchToken: async () => null, verify: ok.verify };
    expect(await startDemoSession({ ...noToken, ip: "a", limiter })).toEqual({ ok: false, status: 503 });
    const badVerify = { fetchToken: ok.fetchToken, verify: async () => ({ error: { message: "expired" } }) };
    expect(await startDemoSession({ ...badVerify, ip: "b", limiter })).toEqual({ ok: false, status: 503 });
  });
});

describe("startDemoSession with simultaneous visitors", () => {
  // Found by the end-to-end tests: Supabase keeps one pending sign-in token per user, so when two
  // visitors click "Try the demo" at once, the second token replaces the first and the first
  // visitor's verify fails ("Email link is invalid or has expired").
  it("gets a fresh token and tries again when Supabase rejects the first", async () => {
    const tokens = ["replaced", "fresh"];
    const fetchToken = vi.fn(async () => tokens.shift() ?? null);
    const verify = vi.fn(async (hash: string) => ({ error: hash === "replaced" ? { message: "expired" } : null }));
    const result = await startDemoSession({ ip: "r1", limiter: createIpLimiter(5, 60_000), fetchToken, verify });
    expect(result).toEqual({ ok: true });
    expect(verify).toHaveBeenLastCalledWith("fresh");
  });

  it("stops after a few attempts and counts as one sign-in for the address limit", async () => {
    const verify = vi.fn(async () => ({ error: { message: "expired" } }));
    const limiter = createIpLimiter(1, 60_000);
    const result = await startDemoSession({ ip: "r2", limiter, fetchToken: async () => "t", verify });
    expect(result).toEqual({ ok: false, status: 503 });
    expect(verify).toHaveBeenCalledTimes(3);
  });
});

describe("startDemoSession time limit", () => {
  it("gives up on a backend that doesn't answer in time, instead of hanging the sign-in", async () => {
    let aborted = false;
    const fetchToken = (signal: AbortSignal) =>
      new Promise<string | null>((resolve) => {
        signal.addEventListener("abort", () => {
          aborted = true;
          resolve(null);
        });
      });
    const result = await startDemoSession({
      ip: "slow",
      limiter: createIpLimiter(5, 60_000),
      fetchToken,
      verify: async () => ({ error: null }),
      timeoutMs: 20,
    });
    expect(result).toEqual({ ok: false, status: 503 });
    expect(aborted).toBe(true); // the request itself is cancelled, not left running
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
