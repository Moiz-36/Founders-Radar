import { describe, expect, it } from "vitest";
import { groupPaidPlans } from "@/lib/priceGroups";
import type { PricePlan } from "@/lib/types";

function plan(fields: Partial<PricePlan> & { id: string; monthly_price: number }): PricePlan {
  return {
    competitor_id: "c1",
    plan: fields.id,
    price: fields.monthly_price,
    currency: "USD",
    billing_period: "month",
    unit: null,
    position: 0,
    extracted_at: "2026-12-10T00:00:00Z",
    ...fields,
  };
}

describe("groupPaidPlans", () => {
  it("never ranks different currencies or per-seat and flat prices in one list", () => {
    // find.md #11: €49 and $49 were ranked as if equal, and per-seat prices sat beside flat
    // ones on the same scale.
    const groups = groupPaidPlans(
      [
        plan({ id: "usd-flat-cheap", monthly_price: 10 }),
        plan({ id: "eur-flat", monthly_price: 49, currency: "EUR" }),
        plan({ id: "usd-seat", monthly_price: 15, unit: "seat" }),
        plan({ id: "usd-flat-dear", monthly_price: 99 }),
        plan({ id: "unknown-currency", monthly_price: 20, currency: null }),
      ],
      false
    );
    expect(groups.map((g) => [g.label, g.plans.map((p) => p.id)])).toEqual([
      ["USD, flat price", ["usd-flat-cheap", "usd-flat-dear"]],
      ["USD, per seat", ["usd-seat"]],
      ["EUR, flat price", ["eur-flat"]],
      ["Currency not stated, flat price", ["unknown-currency"]],
    ]);
    expect(groups[0].max).toBe(99); // each group has its own bar scale
    expect(groups[1].max).toBe(15);
  });

  it("leaves out free, unlisted and one-time plans", () => {
    const groups = groupPaidPlans(
      [
        plan({ id: "free", monthly_price: 0, price: 0 }),
        plan({ id: "paid", monthly_price: 10 }),
        { ...plan({ id: "contact-sales", monthly_price: 0 }), price: null, monthly_price: null },
        { ...plan({ id: "one-time", monthly_price: 0 }), price: 300, monthly_price: null, billing_period: "one_time" },
      ],
      false
    );
    expect(groups.flatMap((g) => g.plans.map((p) => p.id))).toEqual(["paid"]);
  });

  it("with cheapest-only, keeps each competitor's cheapest plan within each group", () => {
    const groups = groupPaidPlans(
      [
        plan({ id: "a-basic", monthly_price: 10, competitor_id: "a" }),
        plan({ id: "a-pro", monthly_price: 30, competitor_id: "a" }),
        plan({ id: "b-pro", monthly_price: 25, competitor_id: "b" }),
        plan({ id: "a-seat", monthly_price: 8, competitor_id: "a", unit: "seat" }),
      ],
      true
    );
    expect(groups.map((g) => g.plans.map((p) => p.id))).toEqual([["a-basic", "b-pro"], ["a-seat"]]);
  });

  it("returns no groups when there are no paid plans", () => {
    expect(groupPaidPlans([], false)).toEqual([]);
  });
});
