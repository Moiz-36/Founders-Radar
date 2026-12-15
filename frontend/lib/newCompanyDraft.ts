"use client";

import { useSyncExternalStore } from "react";
import { SourceType } from "@/lib/types";

// The add-company form's state lives here, at module level, rather than in the page's own
// React state. Two reasons:
// - Discovery takes a while (a search + LLM call per competitor). If the founder opens another
//   page meanwhile, the page unmounts but this module stays alive (client-side navigation
//   keeps the same JS context), so the running discovery keeps writing its results here and
//   they're all there on return.
// - It's also mirrored to sessionStorage, so a full reload of the tab keeps the draft too.
//   A discovery that was cut off by a reload is reported as interrupted, not left "running".

export interface SourceDraft {
  source_type: SourceType;
  url: string;
  // Set when discovery searched for this type and found nothing — shown as a hint so the
  // founder knows to paste a link (or remove the row) rather than wonder why it's empty.
  notFound?: boolean;
}

export interface CompetitorDraft {
  // Stable for the row's lifetime, so a running source lookup finds its row even if the
  // founder renames it or adds/removes other rows meanwhile (find.md #14).
  id: string;
  name: string;
  website: string;
  sources: SourceDraft[];
  confidence?: string;
  // "This is my own company" (see docs/decisions.md) — same pipeline as any competitor, just
  // flagged so it never reads as a threat in generated report language.
  isSelf?: boolean;
  // Discovery state for this competitor's sources.
  sourcesStatus?: "searching" | "done" | "failed";
}

export interface NewCompanyDraft {
  companyName: string;
  companyWebsite: string;
  reportIntervalDays: number;
  competitors: CompetitorDraft[];
  discovering: boolean;
  discoveryNote: string | null;
  error: string | null;
  // The signed-in user the draft belongs to (find.md #30): another user in the same tab never
  // sees it. See claimDraftFor().
  ownerId?: string | null;
}

const LOGIN_EXPIRED = "Your login has expired. Log in again to continue — your draft is kept.";

const STORAGE_KEY = "founders-radar:new-company-draft";

// The source types discovery searches the web for (backend/discovery/source_finder.py's
// SEARCH_QUERIES). One it didn't find comes back as an empty, flagged row.
const SEARCHED_SOURCE_TYPES: SourceType[] = ["pricing", "feature", "job_posting", "review"];

let idCounter = 0;
function newId(): string {
  idCounter += 1;
  return `${Date.now().toString(36)}-${idCounter}-${Math.random().toString(36).slice(2, 8)}`;
}

export function newCompetitorDraft(fields: Partial<CompetitorDraft> = {}): CompetitorDraft {
  return { name: "", website: "", sources: [], ...fields, id: fields.id || newId() };
}

function initialDraft(): NewCompanyDraft {
  return {
    companyName: "",
    companyWebsite: "",
    reportIntervalDays: 7,
    competitors: [],
    discovering: false,
    discoveryNote: null,
    error: null,
  };
}

function loadDraft(): NewCompanyDraft {
  if (typeof window === "undefined") return initialDraft();
  try {
    const raw = window.sessionStorage.getItem(STORAGE_KEY);
    if (!raw) return initialDraft();
    const saved = { ...initialDraft(), ...(JSON.parse(raw) as Partial<NewCompanyDraft>) };
    // Drafts saved before rows had ids get one now.
    saved.competitors = saved.competitors.map((c) => newCompetitorDraft(c));
    // Restored from storage means the page was reloaded, which kills any in-flight request.
    if (saved.discovering || saved.competitors.some((c) => c.sourcesStatus === "searching")) {
      saved.discovering = false;
      saved.competitors = saved.competitors.map((c) =>
        c.sourcesStatus === "searching" ? { ...c, sourcesStatus: "failed" } : c
      );
      saved.discoveryNote = "The search was interrupted by a page reload — results so far are kept below.";
    }
    return saved;
  } catch {
    return initialDraft();
  }
}

let draft: NewCompanyDraft | null = null;
const listeners = new Set<() => void>();

function current(): NewCompanyDraft {
  if (draft === null) draft = loadDraft();
  return draft;
}

export function updateDraft(patch: Partial<NewCompanyDraft> | ((d: NewCompanyDraft) => Partial<NewCompanyDraft>)) {
  const base = current();
  draft = { ...base, ...(typeof patch === "function" ? patch(base) : patch) };
  try {
    window.sessionStorage.setItem(STORAGE_KEY, JSON.stringify(draft));
  } catch {
    // Storage full or blocked — the in-memory draft still works for this visit.
  }
  listeners.forEach((l) => l());
}

// Called by the add-company page with the signed-in user's id. A draft left by someone else
// (a shared computer, a sign-in as another account without signing out) is discarded.
export function claimDraftFor(userId: string) {
  const d = current();
  if (d.ownerId && d.ownerId !== userId) resetDraft();
  if (current().ownerId !== userId) updateDraft({ ownerId: userId });
}

export function resetDraft() {
  draft = initialDraft();
  try {
    window.sessionStorage.removeItem(STORAGE_KEY);
  } catch {
    // ignored
  }
  listeners.forEach((l) => l());
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

const SERVER_SNAPSHOT = initialDraft();

export function useNewCompanyDraft(): NewCompanyDraft {
  return useSyncExternalStore(subscribe, current, () => SERVER_SNAPSHOT);
}

// The current draft, outside React (event handlers, tests).
export function getDraftSnapshot(): NewCompanyDraft {
  return current();
}

export function updateCompetitorAt(index: number, patch: Partial<CompetitorDraft>) {
  updateDraft((d) => ({ competitors: d.competitors.map((c, i) => (i === index ? { ...c, ...patch } : c)) }));
}

// Updates one competitor by its id: its index can shift (rows added/removed) and its name can
// change (the founder edits it) while a lookup is still running.
function updateCompetitorById(id: string, patch: Partial<CompetitorDraft>) {
  updateDraft((d) => ({ competitors: d.competitors.map((c) => (c.id === id ? { ...c, ...patch } : c)) }));
}

function toSourceDrafts(found: { source_type: SourceType; url: string }[]): SourceDraft[] {
  const drafts: SourceDraft[] = found.map((s) => ({ source_type: s.source_type, url: s.url }));
  for (const type of SEARCHED_SOURCE_TYPES) {
    if (!found.some((s) => s.source_type === type)) drafts.push({ source_type: type, url: "", notFound: true });
  }
  return drafts;
}

export async function discoverSourcesFor(id: string) {
  const competitor = current().competitors.find((c) => c.id === id);
  if (!competitor) return;
  const { name, website } = competitor;
  updateCompetitorById(id, { sourcesStatus: "searching" });
  try {
    const res = await fetch("/api/discover/sources", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ competitor_name: name, website: website || null }),
    });
    if (res.status === 401) {
      updateCompetitorById(id, { sourcesStatus: "failed" });
      updateDraft({ error: LOGIN_EXPIRED });
      return;
    }
    if (!res.ok) throw new Error(String(res.status));
    const sources = ((await res.json()).sources ?? []) as { source_type: SourceType; url: string }[];
    updateCompetitorById(id, { sources: toSourceDrafts(sources), sourcesStatus: "done" });
  } catch {
    updateCompetitorById(id, { sourcesStatus: "failed" });
  }
}

export async function runDiscovery() {
  const { companyName, companyWebsite, discovering } = current();
  if (discovering) return; // already running: a second click must not start another (find.md #13)
  if (!companyName.trim()) {
    updateDraft({ error: "Enter a company name first." });
    return;
  }
  updateDraft({ error: null, discoveryNote: null, discovering: true });

  try {
    const res = await fetch("/api/discover/competitors", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ company_name: companyName, website: companyWebsite || null }),
    });
    if (!res.ok) {
      const body = await res.json().catch(() => ({}));
      const error = res.status === 401 ? LOGIN_EXPIRED : (body.error ?? "Competitor discovery failed.");
      updateDraft({ error, discovering: false });
      return;
    }
    const found = ((await res.json()).competitors ?? []) as { name: string; website: string | null; confidence: string }[];
    if (found.length === 0) {
      updateDraft({ discoveryNote: "No competitors found automatically — add them by hand below.", discovering: false });
      return;
    }

    // Keep anything the founder already entered by hand (or their own company); replace only
    // rows that are still blank. A found competitor the founder already has (same name, any
    // case) is skipped, so their own links are never overwritten or duplicated (find.md #15).
    const kept = current().competitors.filter((c) => c.name.trim() || c.isSelf);
    const known = new Set(kept.map((c) => c.name.trim().toLowerCase()));
    const added = found
      .filter((c) => !known.has(c.name.trim().toLowerCase()))
      .map((c) =>
        newCompetitorDraft({
          name: c.name,
          website: c.website ?? "",
          confidence: c.confidence,
          sourcesStatus: "searching",
        })
      );
    updateDraft({
      competitors: [...kept, ...added],
      discoveryNote: `Found ${found.length} competitor${found.length === 1 ? "" : "s"} — finding their pages now…`,
    });

    // One competitor at a time: each lookup is a burst of LLM tokens, and running them all at
    // once is what tripped the LLM provider's per-minute limit and left competitors without
    // sources. Each card fills in as its lookup finishes.
    for (const c of added) {
      await discoverSourcesFor(c.id);
    }

    const failed = current().competitors.filter((c) => c.sourcesStatus === "failed").length;
    updateDraft({
      discoveryNote:
        failed > 0
          ? `Found ${found.length} competitors. Couldn't look up pages for ${failed} of them — use "Find sources again" on those, or add links by hand.`
          : `Found ${found.length} competitor${found.length === 1 ? "" : "s"} — review and edit before you start tracking.`,
    });
  } catch {
    updateDraft({ error: "Could not reach the discovery service." });
  } finally {
    updateDraft({ discovering: false });
  }
}
