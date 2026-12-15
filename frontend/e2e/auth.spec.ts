import { expect, test } from "@playwright/test";
import { createUser, login, uniq } from "./helpers";

test.describe("@smoke auth", () => {
  test("landing page loads", async ({ page }) => {
    await page.goto("/");
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    await expect(page.getByRole("button", { name: "Try the demo" }).first()).toBeVisible();
  });

  test("protected pages send a signed-out visitor to login", async ({ page }) => {
    await page.goto("/dashboard");
    await expect(page).toHaveURL(/\/login\?next=%2Fdashboard/);
  });

  test("sign up lands on an empty dashboard", async ({ page }) => {
    await page.goto("/signup");
    await page.getByLabel("Email").fill(`${uniq("signup")}@e2e.test`);
    await page.getByLabel("Password", { exact: true }).fill("correct-horse-battery");
    await page.getByLabel("Company name").fill("Northstar");
    await page.getByLabel("Your role at the company").fill("Founder");
    await page.getByRole("button", { name: "Create account" }).click();
    await expect(page).toHaveURL(/\/dashboard/);
    await expect(page.getByRole("heading", { name: "Tracked Companies" })).toBeVisible();
  });

  test("login with the right password reaches the dashboard", async ({ page }) => {
    await login(page, await createUser());
    await expect(page.getByRole("heading", { name: "Tracked Companies" })).toBeVisible();
  });

  test("login with a wrong password shows an error and stays on login", async ({ page }) => {
    const user = await createUser();
    await page.goto("/login");
    await page.getByLabel("Email").fill(user.email);
    await page.getByLabel("Password", { exact: true }).fill("wrong-password");
    await page.getByRole("button", { name: "Sign in to Radar" }).click();
    await expect(page.getByText(/invalid/i)).toBeVisible();
    await expect(page).toHaveURL(/\/login/);
  });
});
