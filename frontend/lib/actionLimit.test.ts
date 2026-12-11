import { describe, expect, it, vi } from "vitest";
import { limitAction } from "./actionLimit";

function fakeSupabase(result: { data: unknown; error: unknown }) {
  return { rpc: vi.fn(async () => result) };
}

describe("limitAction (find.md #25)", () => {
  it("lets the action through and records it", async () => {
    const supabase = fakeSupabase({ data: true, error: null });
    expect(await limitAction(supabase, "prices", "c1")).toBeNull();
    expect(supabase.rpc).toHaveBeenCalledWith("record_action", { p_action: "prices", p_subject: "c1" });
  });

  it("answers 429 once the hourly limit is used up", async () => {
    const res = await limitAction(fakeSupabase({ data: false, error: null }), "run", "co1");
    expect(res?.status).toBe(429);
    expect((await res!.json()).error).toMatch(/try again/i);
  });

  it("refuses (503) when the limit can't be checked, instead of allowing unlimited use", async () => {
    const res = await limitAction(fakeSupabase({ data: null, error: { message: "function record_action does not exist" } }), "run");
    expect(res?.status).toBe(503);
  });
});
