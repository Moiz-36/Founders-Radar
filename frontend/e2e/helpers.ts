import { randomUUID } from "node:crypto";
import { expect, type Page } from "@playwright/test";
import { createClient, type SupabaseClient } from "@supabase/supabase-js";
import { E2E } from "./env";

export type TestUser = { id: string; email: string; password: string };

/** Service-role client: bypasses RLS. Only for setting up and checking test data. */
export const admin: SupabaseClient = createClient(E2E.supabaseUrl, E2E.serviceRoleKey, {
  auth: { persistSession: false, autoRefreshToken: false },
});

export function uniq(prefix: string): string {
  return `${prefix}-${randomUUID().slice(0, 8)}`;
}

/** A confirmed user with a random email, created through Supabase's admin API. */
export async function createUser(): Promise<TestUser> {
  const email = `${uniq("user")}@e2e.test`;
  const password = `pw-${randomUUID()}`;
  const { data, error } = await admin.auth.admin.createUser({ email, password, email_confirm: true });
  if (error || !data.user) throw error ?? new Error("createUser failed");
  return { id: data.user.id, email, password };
}

/** A supabase-js client signed in as `user`: talks to the database with that user's RLS rules. */
export async function clientAs(user: TestUser): Promise<SupabaseClient> {
  const client = createClient(E2E.supabaseUrl, E2E.anonKey, {
    auth: { persistSession: false, autoRefreshToken: false },
  });
  const { error } = await client.auth.signInWithPassword({ email: user.email, password: user.password });
  if (error) throw error;
  return client;
}

/** Signs in through the real login form and waits for the dashboard. */
export async function login(page: Page, user: TestUser): Promise<void> {
  await page.goto("/login");
  await page.getByLabel("Email").fill(user.email);
  await page.getByLabel("Password", { exact: true }).fill(user.password);
  await page.getByRole("button", { name: "Sign in to Radar" }).click();
  await expect(page).toHaveURL(/\/dashboard/);
}

export type SeededCompany = { companyId: string; competitorIds: string[] };

/** A company owned by `user` with competitors whose sources point at the fixture sites. */
export async function seedCompany(
  user: TestUser,
  opts: { name?: string; competitors?: { slug: "acme" | "zenta"; name: string; pricingPath?: string }[] } = {}
): Promise<SeededCompany> {
  const { data: company, error } = await admin
    .from("target_companies")
    .insert({ name: opts.name ?? uniq("Northstar"), owner_id: user.id, report_interval_days: 7 })
    .select()
    .single();
  if (error) throw error;
  const competitors = opts.competitors ?? [{ slug: "acme", name: "Acme Boards" }];
  const competitorIds: string[] = [];
  for (const c of competitors) {
    const { data: row, error: cErr } = await admin
      .from("competitors")
      .insert({ target_company_id: company.id, name: c.name, website: `${E2E.siteUrl(c.slug)}/` })
      .select()
      .single();
    if (cErr) throw cErr;
    competitorIds.push(row.id);
    const { error: sErr } = await admin.from("sources").insert({
      competitor_id: row.id,
      source_type: "pricing",
      url: c.pricingPath ? `${E2E.fakeUrl}${c.pricingPath}` : `${E2E.siteUrl(c.slug)}/pricing`,
    });
    if (sErr) throw sErr;
  }
  return { companyId: company.id, competitorIds };
}

/** Changes what a fixture page returns from now on. */
export async function setPage(pathname: string, html: string): Promise<void> {
  const res = await fetch(`${E2E.fakeUrl}/__control/page`, {
    method: "POST",
    body: JSON.stringify({ path: pathname, body: html }),
  });
  expect(res.ok).toBeTruthy();
}

export function pricingPage(title: string, plans: [string, number | null][]): string {
  const rows = plans
    .map(([plan, price]) => `<div>${plan} plan: ${price === null ? "contact sales" : `$${price} per seat per month`}.</div>`)
    .join("");
  return `<html><head><title>${title}</title></head><body><h1>${title}</h1>${rows}</body></html>`;
}

/** Forces the next `times` fake-Groq calls of `kind` ("chat", "pricing", ...) whose messages
 * contain `match` to fail. Use a unique `match`: tests run in parallel against one fake. */
export async function failLlm(kind: string, match: string, status: number, times = 1): Promise<void> {
  await fetch(`${E2E.fakeUrl}/__control/fail`, {
    method: "POST",
    body: JSON.stringify({ kind, match, status, times }),
  });
}

/** Every call the fake Groq has received: [{ kind, messages }]. */
export async function llmCalls(): Promise<{ kind: string; messages: { role: string; content: string }[] }[]> {
  return (await fetch(`${E2E.fakeUrl}/__control/calls`)).json();
}

/** Starts a pipeline run directly on the backend and waits until it is no longer running. */
export async function runPipeline(companyId: string): Promise<void> {
  const res = await fetch(`${E2E.backendUrl}/run/${companyId}`, {
    method: "POST",
    headers: { "X-Pipeline-Secret": E2E.sharedSecret },
  });
  expect(res.status, await res.text()).toBe(202);
  await waitForRunToFinish(companyId);
}

export async function waitForRunToFinish(companyId: string, timeoutMs = 120_000): Promise<void> {
  await expect
    .poll(
      async () => {
        const { data } = await admin.from("target_companies").select("run_status").eq("id", companyId).single();
        return data?.run_status;
      },
      { timeout: timeoutMs, intervals: [1000] }
    )
    .not.toBe("running");
}

/** A report row for `companyId`, inserted directly (no pipeline run). */
export async function seedReport(companyId: string, headline = uniq("Seeded report")): Promise<string> {
  const { data, error } = await admin
    .from("reports")
    .insert({
      target_company_id: companyId,
      week_start: "2026-12-01",
      week_end: "2026-12-08",
      headline,
      executive_summary: "Seeded for an end-to-end test.",
      signal_ids: [],
    })
    .select("id")
    .single();
  if (error) throw error;
  return data.id;
}
