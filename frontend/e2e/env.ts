// Addresses and keys for the end-to-end run. The Supabase keys are the fixed demo keys every
// `supabase start` uses for its local stack (printed by `npx supabase status`): they only work
// against 127.0.0.1 and are not secrets.
export const E2E = {
  // localhost, not 127.0.0.1: Next dev reports its host as localhost, so redirects built from
  // request.url go there, and cookies set on 127.0.0.1 would not follow.
  appUrl: "http://localhost:3100",
  backendUrl: "http://127.0.0.1:8001",
  fakeUrl: "http://127.0.0.1:8765",
  supabaseUrl: "http://127.0.0.1:54321",
  dbUrlSqlAlchemy: "postgresql+psycopg://postgres:postgres@127.0.0.1:54322/postgres",
  anonKey:
    "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJzdXBhYmFzZS1kZW1vIiwicm9sZSI6ImFub24iLCJleHAiOjE5ODM4MTI5OTZ9.CRXP1A7WOeoJeXxjNni43kdQwgnWNReilDMblYTn_I0",
  serviceRoleKey:
    "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJzdXBhYmFzZS1kZW1vIiwicm9sZSI6InNlcnZpY2Vfcm9sZSIsImV4cCI6MTk4MzgxMjk5Nn0.EGIM96RAZx35lJzdJsyH-qQwv8Hdp7fsn3W0YpN81IU",
  sharedSecret: "e2e-shared-secret",
  demoEmail: "demo@e2e.test",
  /** Fixture competitor site, each on its own port (see SITE_PORTS in fake_upstream.py). */
  siteUrl(slug: "northstar" | "acme" | "zenta"): string {
    const port = 8766 + ["northstar", "acme", "zenta"].indexOf(slug);
    return `http://127.0.0.1:${port}/sites/${slug}`;
  },
};
