import type { PricePlan } from "@/lib/types";

// Paid plans split into groups that can honestly be compared: one currency, and either flat
// prices or one per-unit kind ("per seat"). Prices aren't converted between currencies, and a
// per-seat price isn't comparable to a flat one, so ranking them in one list was misleading
// (find.md #11). Each group is sorted cheapest first and has its own bar scale (`max`).

export interface PriceGroup {
  key: string;
  label: string;
  plans: PricePlan[];
  max: number;
}

function isComparablePaid(p: PricePlan): boolean {
  return p.monthly_price !== null && p.monthly_price > 0;
}

export function groupPaidPlans(plans: PricePlan[], cheapestOnly: boolean): PriceGroup[] {
  const byKey = new Map<string, PricePlan[]>();
  for (const p of plans.filter(isComparablePaid)) {
    const key = `${p.currency ?? ""}|${p.unit ?? ""}`;
    byKey.set(key, [...(byKey.get(key) ?? []), p]);
  }

  const groups: PriceGroup[] = [];
  for (const [key, members] of byKey) {
    let list = members;
    if (cheapestOnly) {
      const cheapest = new Map<string, PricePlan>();
      for (const p of list) {
        const current = cheapest.get(p.competitor_id);
        if (!current || p.monthly_price! < current.monthly_price!) cheapest.set(p.competitor_id, p);
      }
      list = Array.from(cheapest.values());
    }
    list = list.slice().sort((a, b) => a.monthly_price! - b.monthly_price!);
    const [currency, unit] = key.split("|");
    groups.push({
      key,
      label: `${currency || "Currency not stated"}, ${unit ? `per ${unit}` : "flat price"}`,
      plans: list,
      max: Math.max(...list.map((p) => p.monthly_price!)),
    });
  }

  // Most-used currency first, "not stated" last; within a currency, flat prices first.
  const currencyCount = new Map<string, number>();
  for (const g of groups) {
    const currency = g.key.split("|")[0];
    currencyCount.set(currency, (currencyCount.get(currency) ?? 0) + g.plans.length);
  }
  return groups.sort((a, b) => {
    const [ca, ua] = a.key.split("|");
    const [cb, ub] = b.key.split("|");
    if (ca !== cb) {
      if (!ca) return 1;
      if (!cb) return -1;
      return currencyCount.get(cb)! - currencyCount.get(ca)! || ca.localeCompare(cb);
    }
    if (!ua) return -1;
    if (!ub) return 1;
    return ua.localeCompare(ub);
  });
}
