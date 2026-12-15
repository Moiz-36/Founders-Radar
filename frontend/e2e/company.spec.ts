import { expect, test } from "@playwright/test";
import { E2E } from "./env";
import {
  admin,
  createUser,
  login,
  pricingPage,
  runPipeline,
  seedCompany,
  setPage,
  uniq,
  waitForRunToFinish,
} from "./helpers";

async function companiesOwnedBy(userId: string) {
  const { data } = await admin.from("target_companies").select("id, name").eq("owner_id", userId);
  return data ?? [];
}

test.describe("add a company", () => {
  test("@smoke adding a competitor by hand starts a run that produces a report", async ({ page }) => {
    test.setTimeout(180_000);
    const user = await createUser();
    await login(page, user);
    const name = uniq("Northstar");

    await page.goto("/company/new");
    await page.getByLabel("Company you're tracking competitors for").fill(name);
    await page.getByRole("button", { name: "Add a competitor manually" }).click();
    await page.getByLabel("Competitor 1 name").fill("Acme Boards");
    await page.getByLabel("Competitor 1 source 1 link").fill(`${E2E.siteUrl("acme")}/pricing`);
    await page.getByRole("button", { name: "Start tracking" }).click();

    await expect(page).toHaveURL(/\/company\/[0-9a-f-]{36}$/);
    await expect(page.getByRole("heading", { name })).toBeVisible();
    const companyId = page.url().split("/").pop()!;
    await waitForRunToFinish(companyId);

    const { data: company } = await admin.from("target_companies").select("run_status").eq("id", companyId).single();
    expect(company?.run_status).toBe("done");

    await page.reload();
    await page.getByRole("link", { name: /E2E headline/ }).click();
    await expect(page).toHaveURL(/\/report\//);
    await expect(page.getByRole("heading", { name: /E2E headline/ })).toBeVisible();
    // The fake analyst quotes the page, so the signal shows the scraped plans.
    await expect(page.getByText(/starter plan: \$9 per seat/i).first()).toBeVisible();
  });

  test("double-clicking Start tracking creates the company once", async ({ page }) => {
    const user = await createUser();
    await login(page, user);
    await page.goto("/company/new");
    await page.getByLabel("Company you're tracking competitors for").fill(uniq("Twice"));
    await page.getByRole("button", { name: "Add a competitor manually" }).click();
    await page.getByLabel("Competitor 1 name").fill("Acme Boards");
    await page.getByLabel("Competitor 1 source 1 link").fill(`${E2E.siteUrl("acme")}/pricing`);
    await page.getByRole("button", { name: "Start tracking" }).dblclick();
    await expect(page).toHaveURL(/\/company\/[0-9a-f-]{36}$/);
    expect(await companiesOwnedBy(user.id)).toHaveLength(1);
  });

  test("the half-filled form survives leaving the page and coming back", async ({ page }) => {
    await login(page, await createUser());
    await page.goto("/company/new");
    await page.getByLabel("Company you're tracking competitors for").fill("Draft Co");
    await page.getByRole("button", { name: "Add a competitor manually" }).click();
    await page.getByLabel("Competitor 1 name").fill("Acme Boards");

    await page.goto("/dashboard");
    await page.goto("/company/new");
    await expect(page.getByLabel("Company you're tracking competitors for")).toHaveValue("Draft Co");
    await expect(page.getByLabel("Competitor 1 name")).toHaveValue("Acme Boards");
  });

  test("a competitor without any source is refused before anything is saved", async ({ page }) => {
    const user = await createUser();
    await login(page, user);
    await page.goto("/company/new");
    await page.getByLabel("Company you're tracking competitors for").fill(uniq("NoSources"));
    await page.getByRole("button", { name: "Add a competitor manually" }).click();
    await page.getByLabel("Competitor 1 name").fill("Acme Boards");
    await page.getByRole("button", { name: "Start tracking" }).click();
    await expect(page.getByText(/add at least one source/)).toBeVisible();
    expect(await companiesOwnedBy(user.id)).toHaveLength(0);
  });

  test("@smoke finding competitors automatically fills in competitors and their pages", async ({ page }) => {
    await login(page, await createUser());
    await page.goto("/company/new");
    await page.getByLabel("Company you're tracking competitors for").fill("Northstar");
    await page.getByLabel("Website (optional, helps discovery)").fill(`${E2E.siteUrl("northstar")}/`);
    await page.getByRole("button", { name: "Find competitors automatically" }).click();

    await expect(page.getByLabel("Competitor 1 name")).toHaveValue("Acme Boards");
    await expect(page.getByLabel("Competitor 2 name")).toHaveValue("Zenta Plan");
    await expect(page.getByLabel("Competitor 1 source 1 link")).toHaveValue(`${E2E.siteUrl("acme")}/pricing`, {
      timeout: 30_000,
    });
  });

  test("deleting a company removes it from the dashboard and the database", async ({ page }) => {
    const user = await createUser();
    const name = uniq("Doomed");
    const { companyId } = await seedCompany(user, { name });
    await login(page, user);
    await page.goto(`/company/${companyId}`);
    await page.getByRole("button", { name: "Delete company" }).click();
    await page.getByRole("button", { name: "Confirm delete" }).click();
    await expect(page).toHaveURL(/\/dashboard/);
    await expect(page.getByText(name)).toHaveCount(0);
    expect(await companiesOwnedBy(user.id)).toHaveLength(0);
  });
});

test.describe("change detection", () => {
  test("a second run reports the price change as a change, not a baseline", async ({ page }) => {
    test.setTimeout(240_000);
    const user = await createUser();
    const path = `/sites/acme/pricing-${uniq("p")}`;
    await setPage(path, pricingPage("Acme Boards pricing", [["Starter", 9], ["Pro", 29]]));
    const { companyId } = await seedCompany(user, { competitors: [{ slug: "acme", name: "Acme Boards", pricingPath: path }] });

    await runPipeline(companyId);
    await setPage(path, pricingPage("Acme Boards pricing", [["Starter", 9], ["Pro", 39]]));
    await runPipeline(companyId);

    const { data: signals } = await admin
      .from("signals")
      .select("is_baseline, what_changed, sources!inner(competitor_id, competitors!inner(target_company_id))")
      .eq("sources.competitors.target_company_id", companyId);
    expect(signals?.filter((s) => s.is_baseline)).toHaveLength(1);
    const changes = signals?.filter((s) => !s.is_baseline) ?? [];
    expect(changes).toHaveLength(1);
    expect(changes[0].what_changed).toContain("$39");

    const { data: reports } = await admin
      .from("reports")
      .select("id")
      .eq("target_company_id", companyId)
      .order("created_at", { ascending: false });
    expect(reports).toHaveLength(2);
    await login(page, user);
    await page.goto(`/report/${reports![0].id}`);
    await expect(page.getByText(/\$39/).first()).toBeVisible();
  });
});
