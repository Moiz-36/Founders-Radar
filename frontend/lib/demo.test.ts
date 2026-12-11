import { describe, expect, it, vi } from "vitest";
import { createIpLimiter, loadIsDemo, rejectIfDemo, startDemoSession } from "./demo";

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
