import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// The draft store keeps module-level state, so each test gets a fresh copy of the module.
async function freshDraftModule() {
  vi.resetModules();
  return import("@/lib/newCompanyDraft");
}

// Stands in for the app's own /api/discover/* routes. Each source lookup waits until the test
// releases it, so tests can act while a search is still running.
function fakeDiscoveryApi(competitors: { name: string; website: string | null; confidence: string }[]) {
  const pendingSources: { name: string; release: () => void }[] = [];
  const calls: string[] = [];
  const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    calls.push(url);
    if (url === "/api/discover/competitors") {
      return new Response(JSON.stringify({ competitors }), { status: 200 });
    }
    if (url === "/api/discover/sources") {
      const { competitor_name } = JSON.parse(String(init?.body));
      await new Promise<void>((release) => pendingSources.push({ name: competitor_name, release }));
      const sources = [{ source_type: "pricing", url: `https://${competitor_name.toLowerCase()}.example/pricing` }];
      return new Response(JSON.stringify({ sources }), { status: 200 });
    }
    throw new Error(`unexpected fetch ${url}`);
  });
  vi.stubGlobal("fetch", fetchMock);
  return { calls, pendingSources };
}

async function until(condition: () => boolean) {
  for (let i = 0; i < 100 && !condition(); i++) await new Promise((r) => setTimeout(r, 0));
  expect(condition()).toBe(true);
}

beforeEach(() => window.sessionStorage.clear());
afterEach(() => vi.unstubAllGlobals());

describe("add-company draft", () => {
  it("starts competitor discovery only once when the button is clicked twice", async () => {
    // find.md #13: a double click ran two searches and added every competitor twice.
    const draft = await freshDraftModule();
    const api = fakeDiscoveryApi([{ name: "Rival", website: "https://rival.example", confidence: "high" }]);
    draft.updateDraft({ companyName: "Acme" });

    const first = draft.runDiscovery();
    const second = draft.runDiscovery();
    await until(() => api.pendingSources.length === 1);
    api.pendingSources.forEach((p) => p.release());
    await Promise.all([first, second]);

    expect(api.calls.filter((u) => u === "/api/discover/competitors")).toHaveLength(1);
    expect(draft.getDraftSnapshot().competitors.map((c) => c.name)).toEqual(["Rival"]);
  });

  it("keeps search results when a competitor is renamed while its pages are being looked up", async () => {
    // find.md #14: results were matched by name, so renaming mid-search lost them and left
    // the card stuck on "searching".
    const draft = await freshDraftModule();
    const api = fakeDiscoveryApi([{ name: "Rival", website: null, confidence: "high" }]);
    draft.updateDraft({ companyName: "Acme" });

    const running = draft.runDiscovery();
    await until(() => api.pendingSources.length === 1);
    draft.updateCompetitorAt(0, { name: "Rival Inc" });
    api.pendingSources[0].release();
    await running;

    const [rival] = draft.getDraftSnapshot().competitors;
    expect(rival.name).toBe("Rival Inc");
    expect(rival.sourcesStatus).toBe("done");
    expect(rival.sources[0].url).toBe("https://rival.example/pricing");
  });

  it("never overwrites or duplicates a competitor the founder already added by hand", async () => {
    // find.md #15: a found competitor with the same name as a hand-added one was added again,
    // and its search results were written over the founder's own links.
    const draft = await freshDraftModule();
    const api = fakeDiscoveryApi([
      { name: "rival", website: null, confidence: "high" },
      { name: "Other", website: null, confidence: "medium" },
    ]);
    draft.updateDraft({
      companyName: "Acme",
      competitors: [
        draft.newCompetitorDraft({
          name: "Rival",
          sources: [{ source_type: "pricing", url: "https://my-own-link.example/pricing" }],
        }),
      ],
    });

    const running = draft.runDiscovery();
    await until(() => api.pendingSources.length === 1);
    api.pendingSources[0].release();
    await running;

    const competitors = draft.getDraftSnapshot().competitors;
    expect(competitors.map((c) => c.name)).toEqual(["Rival", "Other"]);
    expect(competitors[0].sources).toEqual([{ source_type: "pricing", url: "https://my-own-link.example/pricing" }]);
    expect(api.pendingSources.map((p) => p.name)).toEqual(["Other"]); // no lookup for the hand-added one
  });

  it("gives drafts saved before ids existed an id when they're restored", async () => {
    window.sessionStorage.setItem(
      "founders-radar:new-company-draft",
      JSON.stringify({ companyName: "Acme", competitors: [{ name: "Old", website: "", sources: [] }] })
    );
    const draft = await freshDraftModule();
    const [old] = draft.getDraftSnapshot().competitors;
    expect(typeof old.id).toBe("string");
    expect(old.id.length).toBeGreaterThan(0);
  });
});

describe("draft belongs to one signed-in user (find.md #30)", () => {
  beforeEach(() => window.sessionStorage.clear());

  it("is cleared when a different user opens the page in the same tab", async () => {
    let m = await freshDraftModule();
    m.claimDraftFor("user-a");
    m.updateDraft({ companyName: "Secret Co" });

    m = await freshDraftModule(); // e.g. after a reload, now signed in as someone else
    m.claimDraftFor("user-b");
    expect(m.getDraftSnapshot().companyName).toBe("");
  });

  it("is kept for the same user", async () => {
    let m = await freshDraftModule();
    m.claimDraftFor("user-a");
    m.updateDraft({ companyName: "Mine" });

    m = await freshDraftModule();
    m.claimDraftFor("user-a");
    expect(m.getDraftSnapshot().companyName).toBe("Mine");
  });
});

describe("an expired login during discovery (find.md #31)", () => {
  beforeEach(() => window.sessionStorage.clear());
  afterEach(() => vi.unstubAllGlobals());

  it("asks to log in again instead of a generic failure", async () => {
    const m = await freshDraftModule();
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ error: "Not authenticated" }), { status: 401 })));
    m.updateDraft({ companyName: "Acme" });
    await m.runDiscovery();
    expect(m.getDraftSnapshot().error).toMatch(/log in again/i);
  });

  it("says so when a source lookup hits it too", async () => {
    const m = await freshDraftModule();
    vi.stubGlobal("fetch", vi.fn(async () => new Response("{}", { status: 401 })));
    m.updateDraft({ competitors: [m.newCompetitorDraft({ id: "c1", name: "Rival" })] });
    await m.discoverSourcesFor("c1");
    expect(m.getDraftSnapshot().competitors[0].sourcesStatus).toBe("failed");
    expect(m.getDraftSnapshot().error).toMatch(/log in again/i);
  });
});
