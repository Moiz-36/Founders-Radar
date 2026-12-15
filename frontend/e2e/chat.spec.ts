import { expect, test } from "@playwright/test";
import { E2E } from "./env";
import { admin, createUser, failLlm, llmCalls, login, seedCompany, seedReport, uniq } from "./helpers";

async function ask(page: import("@playwright/test").Page, question: string) {
  await page.getByRole("button", { name: "Ask about this report" }).click();
  await page.getByPlaceholder("Ask a question…").fill(question);
  await page.getByRole("button", { name: "Send" }).click();
}

test.describe("report chat", () => {
  test("@smoke the owner gets a streamed answer, and it is still there after a reload", async ({ page }) => {
    const owner = await createUser();
    const { companyId } = await seedCompany(owner);
    const reportId = await seedReport(companyId);
    const question = uniq("What changed with pricing");

    await login(page, owner);
    await page.goto(`/report/${reportId}`);
    await ask(page, question);
    await expect(page.getByText(`Fake answer to: ${question}`)).toBeVisible();

    await page.reload();
    await page.getByRole("button", { name: "Ask about this report" }).click();
    await expect(page.getByText(`Fake answer to: ${question}`)).toBeVisible();
  });

  test("chat needs a signed-in user (find.md #6)", async ({ request }) => {
    const owner = await createUser();
    const { companyId } = await seedCompany(owner);
    const reportId = await seedReport(companyId);
    await admin.from("reports").update({ visibility: "public" }).eq("id", reportId);

    const viaApp = await request.post("/api/chat", { data: { scope: "report", id: reportId, question: "hi" } });
    expect(viaApp.status()).toBe(401);

    const direct = await request.post(`${E2E.backendUrl}/chat/report/${reportId}`, {
      headers: { "X-Pipeline-Secret": E2E.sharedSecret },
      data: { question: "hi" },
    });
    expect(direct.status()).toBe(422);
  });

  test("two viewers of one report never see or feed each other's chat (find.md #5)", async ({ browser, page }) => {
    const owner = await createUser();
    const guest = await createUser();
    const { companyId } = await seedCompany(owner);
    const reportId = await seedReport(companyId);
    await admin.from("reports").update({ visibility: "public" }).eq("id", reportId);
    const ownerQuestion = uniq("owner secret question");
    const guestQuestion = uniq("guest question");

    await login(page, owner);
    await page.goto(`/report/${reportId}`);
    await ask(page, ownerQuestion);
    await expect(page.getByText(`Fake answer to: ${ownerQuestion}`)).toBeVisible();

    const guestPage = await browser.newPage();
    await login(guestPage, guest);
    await guestPage.goto(`/report/${reportId}`);
    await ask(guestPage, guestQuestion);
    await expect(guestPage.getByText(`Fake answer to: ${guestQuestion}`)).toBeVisible();
    await expect(guestPage.getByText(ownerQuestion)).toHaveCount(0);

    const guestCall = (await llmCalls()).find(
      (c) => c.kind === "chat" && c.messages.some((m) => m.content.includes(guestQuestion))
    );
    expect(guestCall).toBeDefined();
    expect(JSON.stringify(guestCall!.messages)).not.toContain(ownerQuestion);
  });

  test("a busy AI gives a clear message within the chat wait limit (find.md #18)", async ({ page }) => {
    const owner = await createUser();
    const { companyId } = await seedCompany(owner);
    const reportId = await seedReport(companyId);
    await login(page, owner);
    await page.goto(`/report/${reportId}`);

    // Groq asks for 30s, more than chat's 20s wait limit: answer "busy" at once, no waiting.
    const question = uniq("busy question");
    await failLlm("chat", question, 429, 20);
    const started = Date.now();
    await ask(page, question);
    await expect(page.getByText(/The AI is busy right now/)).toBeVisible({ timeout: 40_000 });
    expect(Date.now() - started).toBeLessThan(10_000);
  });
});
