import { execFileSync } from "node:child_process";
import path from "node:path";
import { defineConfig, devices } from "@playwright/test";
import { E2E } from "./e2e/env";

// End-to-end tests (find.md section 6): the real Next.js app and the real FastAPI backend
// against a local Supabase (`npx supabase start` in the repo root). Groq, Tavily, Yahoo, HN
// and the competitor websites are all served by e2e/fake_upstream.py, so no paid or outside
// call is made. Run: npm run e2e
const repoRoot = path.resolve(__dirname, "..");
const python = path.join(repoRoot, ".venv", process.platform === "win32" ? "Scripts/python.exe" : "bin/python");

const backendEnv = {
  DATABASE_URL: E2E.dbUrlSqlAlchemy,
  SUPABASE_URL: E2E.supabaseUrl,
  SUPABASE_SERVICE_ROLE_KEY: E2E.serviceRoleKey,
  GROQ_API_KEY: "fake",
  TAVILY_API_KEY: "fake",
  GROQ_BASE_URL: `${E2E.fakeUrl}/groq`,
  TAVILY_SEARCH_URL: `${E2E.fakeUrl}/tavily`,
  YAHOO_CHART_URL: `${E2E.fakeUrl}/yahoo/{ticker}`,
  HN_SEARCH_BY_DATE_URL: `${E2E.fakeUrl}/hn`,
  FETCH_ALLOW_HOSTS: "127.0.0.1",
  PIPELINE_SHARED_SECRET: E2E.sharedSecret,
  HF_HUB_OFFLINE: "1",
};

// The config file is loaded again in every worker; the reset must run once, in the runner.
// E2E_SKIP_RESET=1 keeps the current local database (faster when rerunning one spec).
if (!process.env.E2E_DB_RESET_DONE && !process.env.E2E_SKIP_RESET) {
  execFileSync(python, [path.join(__dirname, "e2e", "reset_db.py")], {
    cwd: repoRoot,
    env: { ...process.env, ...backendEnv },
    stdio: "inherit",
  });
  process.env.E2E_DB_RESET_DONE = "1";
}

export default defineConfig({
  testDir: "./e2e",
  testMatch: "**/*.spec.ts",
  fullyParallel: true,
  workers: 3,
  retries: 0,
  timeout: 60_000,
  expect: { timeout: 15_000 },
  reporter: [["list"], ["html", { open: "never" }]],
  use: {
    baseURL: E2E.appUrl,
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
  webServer: [
    {
      command: `"${python}" e2e/fake_upstream.py 8765`,
      url: `${E2E.fakeUrl}/robots.txt`,
      reuseExistingServer: false,
    },
    {
      command: `"${python}" -m uvicorn backend.main:app --port 8001`,
      cwd: repoRoot,
      url: `${E2E.backendUrl}/health`,
      env: backendEnv,
      timeout: 180_000,
      reuseExistingServer: false,
    },
    {
      command: "npx next dev -p 3100",
      url: `${E2E.appUrl}/login`,
      env: {
        NEXT_DIST_DIR: ".next-e2e",
        NEXT_PUBLIC_SUPABASE_URL: E2E.supabaseUrl,
        NEXT_PUBLIC_SUPABASE_ANON_KEY: E2E.anonKey,
        PIPELINE_API_BASE_URL: E2E.backendUrl,
        PIPELINE_SHARED_SECRET: E2E.sharedSecret,
      },
      timeout: 180_000,
      reuseExistingServer: false,
    },
  ],
});
