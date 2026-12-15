import { expect, test } from "@playwright/test";
import { E2E } from "./env";
import { admin, createUser, login, runPipeline, seedCompany } from "./helpers";

async function count(table: "price_plans" | "funding_rounds", competitorId: string): Promise<number> {
  const { count: n } = await admin.from(table).select("*", { count: "exact", head: true }).eq("competitor_id", competitorId);
  return n ?? 0;
}

/** A company after its first run, once the automatic price and funding lookups have landed. */
async function companyWithMarketData() {
  const user = await createUser();
  const seeded = await seedCompany(user);
  await runPipeline(seeded.companyId);
  const competitorId = seeded.competitorIds[0];
  await expect.poll(() => count("price_plans", competitorId), { timeout: 60_000 }).toBe(3);
  await expect.poll(() => count("funding_rounds", competitorId), { timeout: 60_000 }).toBe(1);
  return { user, ...seeded, competitorId };
}

function backendPost(path: string) {
  return fetch(`${E2E.backendUrl}${path}`, { method: "POST", headers: { "X-Pipeline-Secret": E2E.sharedSecret } });
}

test.describe("market data", () => {
  test.setTimeout(180_000);

  test("@smoke the company page shows the plans and funding round found after a run", async ({ page }) => {
    const { user, companyId } = await companyWithMarketData();
    await login(page, user);
    await page.goto(`/company/${companyId}`);
    await expect(page.getByText("Acme Boards · Starter")).toBeVisible();
    await expect(page.getByText("Acme Boards · Pro")).toBeVisible();
    // Each competitor's rounds sit in a collapsed <details>, summarised as "$12M raised · 1 round".
    const summary = page.locator("summary", { hasText: "$12M raised" });
    await summary.click();
    await expect(page.getByText("Series A", { exact: true })).toBeVisible();
  });

  test("simultaneous price refreshes store each plan once (find.md #2)", async () => {
    const { competitorId } = await companyWithMarketData();
    await admin.from("price_plans").delete().eq("competitor_id", competitorId);
    await admin.from("sources").update({ prices_checked_hash: null }).eq("competitor_id", competitorId);

    const responses = await Promise.all([1, 2, 3].map(() => backendPost(`/market/competitors/${competitorId}/prices`)));
    expect(responses.map((r) => r.status)).toEqual([200, 200, 200]);

    const { data: plans } = await admin.from("price_plans").select("plan").eq("competitor_id", competitorId);
    expect(plans?.map((p) => p.plan).sort()).toEqual(["Enterprise", "Pro", "Starter"]);
  });

  test("simultaneous funding lookups store each round once (find.md #3)", async () => {
    const { competitorId } = await companyWithMarketData();
    await admin.from("funding_rounds").delete().eq("competitor_id", competitorId);

    const responses = await Promise.all([1, 2, 3].map(() => backendPost(`/market/competitors/${competitorId}/funding`)));
    expect(responses.map((r) => r.status)).toEqual([200, 200, 200]);

    const { data: rounds } = await admin.from("funding_rounds").select("round").eq("competitor_id", competitorId);
    expect(rounds?.map((r) => r.round)).toEqual(["Series A"]);
  });
});
