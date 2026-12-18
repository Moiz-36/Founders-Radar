import { expect, test, type Page } from "@playwright/test";
import { createClient } from "@supabase/supabase-js";
import { E2E } from "./env";
import { admin } from "./helpers";

// Demo mode. Seed idempotency is covered by tests/test_demo.py; the demo
// sign-in is rate limited per IP (10 a minute), so these tests sign in once each.

async function tryDemo(page: Page) {
  await page.goto("/");
  await page.getByRole("button", { name: "Try the demo" }).first().click();
  await expect(page).toHaveURL(/\/dashboard/);
}

async function demoIds() {
  const { data: profile } = await admin.from("profiles").select("id").eq("is_demo", true).single();
  const { data: company } = await admin
    .from("target_companies")
    .select("id, competitors(id)")
    .eq("owner_id", profile!.id)
    .single();
  return { userId: profile!.id, companyId: company!.id, competitorId: company!.competitors[0].id };
}

/** A supabase-js client signed in as the demo user, the same way /demo/session does it. */
async function demoClient() {
  const { data, error } = await admin.auth.admin.generateLink({ type: "magiclink", email: E2E.demoEmail });
  if (error) throw error;
  const client = createClient(E2E.supabaseUrl, E2E.anonKey, { auth: { persistSession: false } });
  const { error: verifyError } = await client.auth.verifyOtp({ token_hash: data.properties.hashed_token, type: "email" });
  if (verifyError) throw verifyError;
  return client;
}

test.describe("demo mode", () => {
  test("@smoke Try the demo opens the seeded dashboard with the demo banner, no login form", async ({ page }) => {
    await tryDemo(page);
    await expect(page.getByText("You're viewing a demo. Changes are disabled.")).toBeVisible();
    await expect(page.getByText("Northwind Tasks").first()).toBeVisible();
    await expect(page.getByLabel("Password", { exact: true })).toHaveCount(0);
  });

  test("the waiting page shown while the backend wakes up retries on its own and opens the demo", async ({ page }) => {
    await page.goto("/demo/starting?attempt=2");
    await expect(page.getByRole("heading", { name: "Starting the demo" })).toBeVisible();
    await expect(page).toHaveURL(/\/dashboard/);
    await expect(page.getByText("You're viewing a demo. Changes are disabled.")).toBeVisible();
  });

  test("write buttons are disabled and write API routes refuse the demo user", async ({ page }) => {
    const { companyId, competitorId } = await demoIds();
    await tryDemo(page);

    await page.goto(`/company/${companyId}`);
    await expect(page.getByRole("button", { name: "Run report now (disabled in demo)" })).toBeDisabled();
    await page.goto("/company/new");
    await expect(page.getByRole("button", { name: "Start tracking" })).toBeDisabled();
    await expect(page.getByRole("button", { name: "Find competitors automatically" })).toBeDisabled();

    const writeRoutes: [string, object][] = [
      [`/api/companies/${companyId}/run`, {}],
      [`/api/competitors/${competitorId}/prices`, {}],
      [`/api/competitors/${competitorId}/funding`, {}],
      ["/api/discover/competitors", { name: "Northwind Tasks" }],
      ["/api/discover/sources", { name: "Acme Boards" }],
    ];
    for (const [route, data] of writeRoutes) {
      const res = await page.request.post(route, { data });
      expect(res.status(), route).toBe(403);
    }
  });

  test("the database refuses the demo user's direct writes", async () => {
    const { userId, companyId, competitorId } = await demoIds();
    const demo = await demoClient();

    const { error: insertError } = await demo
      .from("target_companies")
      .insert({ name: "Demo write", owner_id: userId, report_interval_days: 7 });
    expect(insertError).not.toBeNull();
    const { error: competitorError } = await demo
      .from("competitors")
      .insert({ target_company_id: companyId, name: "Demo write" });
    expect(competitorError).not.toBeNull();

    await demo.from("target_companies").update({ name: "Defaced" }).eq("id", companyId);
    await demo.from("competitors").delete().eq("id", competitorId);

    const { data: company } = await admin.from("target_companies").select("name").eq("id", companyId).single();
    expect(company?.name).toBe("Northwind Tasks");
    const { data: competitor } = await admin.from("competitors").select("id").eq("id", competitorId);
    expect(competitor).toHaveLength(1);
  });
});
