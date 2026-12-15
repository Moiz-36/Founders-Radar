import { expect, test } from "@playwright/test";
import { E2E } from "./env";
import { admin, clientAs, createUser, login, seedCompany, seedReport, uniq } from "./helpers";

test.describe("report sharing", () => {
  test("@smoke a private report is hidden from other users and signed-out visitors", async ({ browser, page }) => {
    const owner = await createUser();
    const { companyId } = await seedCompany(owner);
    const headline = uniq("Private report");
    const reportId = await seedReport(companyId, headline);

    await login(page, owner);
    await page.goto(`/report/${reportId}`);
    await expect(page.getByRole("heading", { name: headline })).toBeVisible();

    const stranger = await browser.newPage();
    await login(stranger, await createUser());
    await stranger.goto(`/report/${reportId}`);
    await expect(stranger.getByRole("heading", { name: "Not shared with you" })).toBeVisible();

    const anon = await browser.newPage();
    await anon.goto(`/report/${reportId}`);
    await expect(anon.getByRole("heading", { name: "Log in to view this report" })).toBeVisible();
  });

  test("making a report public lets anyone with the link read it", async ({ browser, page }) => {
    const owner = await createUser();
    const { companyId } = await seedCompany(owner);
    const headline = uniq("Public report");
    const reportId = await seedReport(companyId, headline);

    await login(page, owner);
    await page.goto(`/report/${reportId}`);
    await page.getByRole("button", { name: /Share/ }).click();
    await page.getByRole("radio", { name: /Public/ }).check();
    await expect
      .poll(async () => (await admin.from("reports").select("visibility").eq("id", reportId).single()).data?.visibility)
      .toBe("public");

    const anon = await browser.newPage();
    await anon.goto(`/report/${reportId}`);
    await expect(anon.getByRole("heading", { name: headline })).toBeVisible();
  });

  test("an invited user can read a private report", async ({ browser, page }) => {
    const owner = await createUser();
    const guest = await createUser();
    const { companyId } = await seedCompany(owner);
    const headline = uniq("Invite report");
    const reportId = await seedReport(companyId, headline);

    await login(page, owner);
    await page.goto(`/report/${reportId}`);
    await page.getByRole("button", { name: /Share/ }).click();
    await page.getByPlaceholder("name@company.com").fill(guest.email);
    await page.getByRole("button", { name: "Invite", exact: true }).click();
    await expect(page.getByText(guest.email)).toBeVisible();

    const guestPage = await browser.newPage();
    await login(guestPage, guest);
    await guestPage.goto(`/report/${reportId}`);
    await expect(guestPage.getByRole("heading", { name: headline })).toBeVisible();
  });
});

test.describe("database access rules (RLS) through the public API", () => {
  test("@smoke another user can't read, change or add to someone else's company", async () => {
    const owner = await createUser();
    const { companyId, competitorIds } = await seedCompany(owner);
    const reportId = await seedReport(companyId);
    const other = await clientAs(await createUser());

    for (const [table, id] of [
      ["target_companies", companyId],
      ["competitors", competitorIds[0]],
      ["reports", reportId],
    ] as const) {
      const { data } = await other.from(table).select("id").eq("id", id);
      expect(data, table).toEqual([]);
    }
    const { data: sources } = await other.from("sources").select("id").eq("competitor_id", competitorIds[0]);
    expect(sources).toEqual([]);

    await other.from("target_companies").update({ name: "hijacked" }).eq("id", companyId);
    await other.from("reports").update({ visibility: "public" }).eq("id", reportId);
    const { error: insertError } = await other
      .from("competitors")
      .insert({ target_company_id: companyId, name: "Intruder", website: E2E.siteUrl("zenta") });
    expect(insertError).not.toBeNull();

    const { data: company } = await admin.from("target_companies").select("name").eq("id", companyId).single();
    expect(company?.name).not.toBe("hijacked");
    const { data: report } = await admin.from("reports").select("visibility").eq("id", reportId).single();
    expect(report?.visibility).toBe("private");
  });

  test("a signed-out visitor can read no company data with the anon key, only public reports", async () => {
    const owner = await createUser();
    const { companyId } = await seedCompany(owner);
    const privateReport = await seedReport(companyId);
    const { createClient } = await import("@supabase/supabase-js");
    const anon = createClient(E2E.supabaseUrl, E2E.anonKey, { auth: { persistSession: false } });
    for (const table of ["target_companies", "competitors", "sources", "chat_messages", "report_shares"]) {
      const { data } = await anon.from(table).select("*").limit(5);
      expect(data ?? [], table).toEqual([]);
    }
    const { data: reports } = await anon.from("reports").select("id, visibility");
    expect(reports?.map((r) => r.id)).not.toContain(privateReport);
    expect(reports?.every((r) => r.visibility === "public")).toBe(true);
  });
});
