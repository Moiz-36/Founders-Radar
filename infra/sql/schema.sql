-- Founder's Radar database schema (Supabase / Postgres + pgvector)
-- Matches backend/db/models.py. Run once against a fresh Supabase project.

CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE target_companies (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    name TEXT NOT NULL,
    created_at TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE competitors (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    target_company_id UUID REFERENCES target_companies(id),
    name TEXT NOT NULL,
    website TEXT
);

CREATE TABLE sources (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    competitor_id UUID REFERENCES competitors(id),
    source_type TEXT CHECK (source_type IN ('pricing', 'feature', 'job_posting', 'news', 'community')),
    url TEXT NOT NULL,
    last_content_hash TEXT,
    last_checked_at TIMESTAMPTZ
);

CREATE TABLE snapshots (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    source_id UUID REFERENCES sources(id),
    content TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    embedding VECTOR(384),  -- local sentence-transformers all-MiniLM-L6-v2 (see backend/detection/change_detector.py)
    fetched_at TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE signals (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    source_id UUID REFERENCES sources(id),
    old_snapshot_id UUID REFERENCES snapshots(id),
    new_snapshot_id UUID REFERENCES snapshots(id),
    similarity_score FLOAT,
    what_changed TEXT,
    why_it_matters TEXT,
    suggested_response TEXT,
    priority TEXT CHECK (priority IN ('high', 'medium', 'low')),
    validated BOOLEAN DEFAULT false,
    created_at TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE reports (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    target_company_id UUID REFERENCES target_companies(id),
    week_start DATE NOT NULL,
    week_end DATE NOT NULL,
    headline TEXT,
    executive_summary TEXT,
    signal_ids UUID[],
    chart_data JSONB,
    pdf_url TEXT,
    created_at TIMESTAMPTZ DEFAULT now()
);

-- No approximate index (ivfflat/HNSW) on `embedding` for now — an ivfflat index built with a
-- `lists` count sized for a large table (the original `lists = 100` here) badly under-recalls
-- on a small one: with only a handful of rows spread across 100 near-empty clusters, similarity
-- search silently returned ZERO matches for every query (found 2026-09-15 debugging
-- backend/chat/qa.py's company-scoped chat — the same bug was already silently starving
-- analysis/analyst.py's retrieve_related_context() of its "related historical context" input).
-- A plain sequential scan is exact and effectively free at current row counts (verified:
-- `SET enable_indexscan = off` immediately fixed retrieval). Add an ivfflat/HNSW index back
-- once `snapshots` has enough rows (thousands+) for an approximate index to actually pay off —
-- size `lists` to roughly sqrt(row count) at that point, not a fixed guess.

-- The frontend reads reports/signals with the public anon key (see docs/07-frontend.md) —
-- Supabase enables RLS by default with zero policies, which silently returns no rows
-- rather than erroring. Single-user portfolio project, no sensitive data, so a public
-- read-only policy is enough; all writes go through the pipeline's direct DB connection
-- (DATABASE_URL), not the anon key, so anon gets SELECT only.
ALTER TABLE reports ENABLE ROW LEVEL SECURITY;
ALTER TABLE signals ENABLE ROW LEVEL SECURITY;
CREATE POLICY "public read access" ON reports FOR SELECT USING (true);
CREATE POLICY "public read access" ON signals FOR SELECT USING (true);

-- v2 multi-tenancy (docs/09-v2-plan.md, Phase 1). Run against the existing live project —
-- this file stays append-only/cumulative rather than a separate migrations folder, matching
-- how the RLS section above was added.

ALTER TABLE target_companies ADD COLUMN IF NOT EXISTS owner_id UUID REFERENCES auth.users(id);
ALTER TABLE sources ADD COLUMN IF NOT EXISTS status TEXT NOT NULL DEFAULT 'active'
    CHECK (status IN ('active', 'broken', 'needs_review'));

-- reports/signals deliberately KEEP the public-read policy above — a report link is meant to
-- be shareable without an account (and this is how the ComplyDo pilot report stays viewable
-- as a portfolio demo, since it has no owner). Only the account-management surface
-- (target_companies/competitors/sources: who tracks what) is owner-scoped, since that reveals
-- a user's competitive-intelligence strategy and must not be readable or writable by others.
ALTER TABLE target_companies ENABLE ROW LEVEL SECURITY;
ALTER TABLE competitors ENABLE ROW LEVEL SECURITY;
ALTER TABLE sources ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "owner full access" ON target_companies;
CREATE POLICY "owner full access" ON target_companies
    FOR ALL USING (owner_id = auth.uid()) WITH CHECK (owner_id = auth.uid());

DROP POLICY IF EXISTS "owner full access" ON competitors;
CREATE POLICY "owner full access" ON competitors
    FOR ALL USING (
        EXISTS (
            SELECT 1 FROM target_companies tc
            WHERE tc.id = competitors.target_company_id AND tc.owner_id = auth.uid()
        )
    ) WITH CHECK (
        EXISTS (
            SELECT 1 FROM target_companies tc
            WHERE tc.id = competitors.target_company_id AND tc.owner_id = auth.uid()
        )
    );

DROP POLICY IF EXISTS "owner full access" ON sources;
CREATE POLICY "owner full access" ON sources
    FOR ALL USING (
        EXISTS (
            SELECT 1 FROM competitors c
            JOIN target_companies tc ON tc.id = c.target_company_id
            WHERE c.id = sources.competitor_id AND tc.owner_id = auth.uid()
        )
    ) WITH CHECK (
        EXISTS (
            SELECT 1 FROM competitors c
            JOIN target_companies tc ON tc.id = c.target_company_id
            WHERE c.id = sources.competitor_id AND tc.owner_id = auth.uid()
        )
    );

-- User-configurable report cadence (docs/09-v2-plan.md). Default 7 matches the original
-- hardcoded weekly schedule. See _is_report_due() in backend/main.py.
ALTER TABLE target_companies ADD COLUMN IF NOT EXISTS report_interval_days INTEGER NOT NULL DEFAULT 7
    CHECK (report_interval_days > 0);

-- Marks the one-time "here's what we found" baseline summary generated the first time a
-- source is ever collected, instead of an empty first report. See summarize_baseline() in
-- backend/analysis/analyst.py.
ALTER TABLE signals ADD COLUMN IF NOT EXISTS is_baseline BOOLEAN NOT NULL DEFAULT false;

-- snapshots had RLS enabled on the live project (via the Supabase dashboard) but zero
-- policies, meaning nobody could read it via the anon key — not a leak, but it also silently
-- blocked the "see what was actually captured" snapshot view added in docs/09-v2-plan.md.
-- Owner-scoped read, same join pattern as the sources policy above.
-- The ENABLE was missing from this file until 2026-11-17 (caught by tests/test_rls.py): tables
-- created through SQL do NOT get RLS by default, so a database built from this file alone left
-- every snapshot — the full scraped content of every user's competitor pages — readable by
-- anyone with the anon key. Idempotent on a database where it's already enabled.
ALTER TABLE snapshots ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS "owner read access" ON snapshots;
CREATE POLICY "owner read access" ON snapshots
    FOR SELECT USING (
        EXISTS (
            SELECT 1 FROM sources s
            JOIN competitors c ON c.id = s.competitor_id
            JOIN target_companies tc ON tc.id = c.target_company_id
            WHERE s.id = snapshots.source_id AND tc.owner_id = auth.uid()
        )
    );

-- (Legacy, unused since 2026-11-17: PDFs are rendered on demand now — backend/report/pdf_renderer.py.)
-- Private bucket for rendered report PDFs (formerly backend/report/storage.py). Not public: these are
-- per-tenant competitive-intelligence reports. The backend uploads and signs URLs using the
-- service role key, which bypasses RLS entirely, so no storage.objects policies are needed
-- here — only the service role can ever read/write this bucket directly.
INSERT INTO storage.buckets (id, name, public)
VALUES ('reports', 'reports', false)
ON CONFLICT (id) DO NOTHING;

-- Account-holder profile info (company name, job title) collected at signup — not the
-- TargetCompany being tracked, which is a separate concept added later in the add-company
-- flow. Populated via a trigger on auth.users rather than an app-level insert after signUp(),
-- so it's filled in immediately even when email confirmation is pending (no session yet at
-- that point) and works the same for Google OAuth signups (no signup form at all there).
CREATE TABLE IF NOT EXISTS profiles (
    id UUID PRIMARY KEY REFERENCES auth.users(id) ON DELETE CASCADE,
    company_name TEXT,
    job_title TEXT,
    created_at TIMESTAMPTZ DEFAULT now()
);

ALTER TABLE profiles ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "owner full access" ON profiles;
CREATE POLICY "owner full access" ON profiles
    FOR ALL USING (auth.uid() = id) WITH CHECK (auth.uid() = id);

-- Uses $tag$ dollar-quoting throughout (function body AND the two JSON key literals) instead
-- of single quotes — copy-pasting this through a chat UI/terminal previously mangled straight
-- quotes into smart quotes, breaking the string literal. Dollar-quoting has nothing to corrupt.
CREATE OR REPLACE FUNCTION handle_new_user()
RETURNS TRIGGER AS $func$
BEGIN
    INSERT INTO public.profiles (id, company_name, job_title)
    VALUES (
        new.id,
        new.raw_user_meta_data->>$$company_name$$,
        new.raw_user_meta_data->>$$job_title$$
    );
    RETURN new;
END;
$func$ LANGUAGE plpgsql SECURITY DEFINER;

DROP TRIGGER IF EXISTS on_auth_user_created ON auth.users;
CREATE TRIGGER on_auth_user_created
    AFTER INSERT ON auth.users
    FOR EACH ROW EXECUTE PROCEDURE handle_new_user();

-- Custom dashboard (widget builder): a user picks a company, optionally narrows to one
-- competitor and/or one signal type, and a display mode — the widget then pulls live from
-- the same signals/sources data the company page already shows, just filtered/aggregated
-- differently. Unlike reports/signals, this table stores owner_id directly (like
-- target_companies) since a widget has no existing owner-scoped parent row to join through.
CREATE TABLE IF NOT EXISTS dashboard_widgets (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    owner_id UUID NOT NULL REFERENCES auth.users(id),
    target_company_id UUID NOT NULL REFERENCES target_companies(id) ON DELETE CASCADE,
    -- NULL = "all competitors" for this company. ON DELETE SET NULL rather than CASCADE:
    -- removing one competitor shouldn't delete a widget that also covers its siblings.
    competitor_id UUID REFERENCES competitors(id) ON DELETE SET NULL,
    -- NULL = "all signal types".
    source_type TEXT CHECK (source_type IN ('pricing', 'feature', 'job_posting', 'news', 'community')),
    display TEXT NOT NULL CHECK (display IN ('feed', 'bar', 'line')),
    title TEXT,
    position INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ DEFAULT now()
);

ALTER TABLE dashboard_widgets ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "owner full access" ON dashboard_widgets;
CREATE POLICY "owner full access" ON dashboard_widgets
    FOR ALL USING (owner_id = auth.uid()) WITH CHECK (owner_id = auth.uid());

-- Report sharing (Google-Drive style): a report is private by default (owner only); the
-- owner can flip it public (anyone with the link) or invite specific people by email. This
-- replaces the old "public read access using (true)" policy on reports/signals, which made
-- every report world-readable via the anon key regardless of link possession — harmless for
-- the single-tenant ComplyDo pilot, a real gap once real users' competitive data is at stake.
ALTER TABLE reports ADD COLUMN IF NOT EXISTS visibility TEXT NOT NULL DEFAULT 'private'
    CHECK (visibility IN ('private', 'public'));

-- Backfill: the ComplyDo pilot report has no owner (owner_id IS NULL on its target_company)
-- and must stay viewable as a public portfolio demo; every other existing report defaults
-- to private, matching a real tenant's expectation that their competitive intel isn't public.
UPDATE reports SET visibility = 'public'
WHERE target_company_id IN (SELECT id FROM target_companies WHERE owner_id IS NULL);

CREATE TABLE IF NOT EXISTS report_shares (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    report_id UUID NOT NULL REFERENCES reports(id) ON DELETE CASCADE,
    email TEXT NOT NULL,
    invited_at TIMESTAMPTZ DEFAULT now(),
    UNIQUE (report_id, email)
);

-- SECURITY DEFINER: called by the reports/signals policies below instead of querying
-- report_shares inline. A policy's subquery runs as the CURRENT viewer, and report_shares is
-- locked to the report's owner (policy further down) — an invited (non-owner) viewer has no
-- SELECT grant on report_shares, so an inline EXISTS against it would silently evaluate to
-- false for exactly the person it's supposed to admit. This function runs with its owner's
-- privileges, bypassing that restriction internally, and only ever returns a boolean — it
-- never exposes the invite list itself to the caller.
CREATE OR REPLACE FUNCTION is_report_shared_with_me(target_report_id UUID)
RETURNS BOOLEAN AS $func$
    SELECT EXISTS (
        SELECT 1 FROM report_shares
        WHERE report_id = target_report_id
        AND lower(email) = lower(auth.jwt()->>'email')
    );
$func$ LANGUAGE sql SECURITY DEFINER STABLE SET search_path = public;

ALTER TABLE report_shares ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "report owner manages shares" ON report_shares;
CREATE POLICY "report owner manages shares" ON report_shares
    FOR ALL USING (
        EXISTS (
            SELECT 1 FROM reports r
            JOIN target_companies tc ON tc.id = r.target_company_id
            WHERE r.id = report_shares.report_id AND tc.owner_id = auth.uid()
        )
    ) WITH CHECK (
        EXISTS (
            SELECT 1 FROM reports r
            JOIN target_companies tc ON tc.id = r.target_company_id
            WHERE r.id = report_shares.report_id AND tc.owner_id = auth.uid()
        )
    );

-- Two permissive SELECT policies on reports (Postgres ORs them): the owner always sees their
-- own reports; everyone else needs the report to be public or themselves invited.
DROP POLICY IF EXISTS "public read access" ON reports;

DROP POLICY IF EXISTS "owner read access" ON reports;
CREATE POLICY "owner read access" ON reports
    FOR SELECT USING (
        EXISTS (SELECT 1 FROM target_companies tc WHERE tc.id = reports.target_company_id AND tc.owner_id = auth.uid())
    );

DROP POLICY IF EXISTS "shared read access" ON reports;
CREATE POLICY "shared read access" ON reports
    FOR SELECT USING (
        visibility = 'public' OR is_report_shared_with_me(reports.id)
    );

-- Needed so the owner can toggle visibility (and, later, other report fields) from the
-- frontend via the anon key + session — previously reports had no UPDATE policy at all since
-- every write went through the pipeline's direct DATABASE_URL connection, which bypasses RLS.
DROP POLICY IF EXISTS "owner can update report" ON reports;
CREATE POLICY "owner can update report" ON reports
    FOR UPDATE USING (
        EXISTS (SELECT 1 FROM target_companies tc WHERE tc.id = reports.target_company_id AND tc.owner_id = auth.uid())
    ) WITH CHECK (
        EXISTS (SELECT 1 FROM target_companies tc WHERE tc.id = reports.target_company_id AND tc.owner_id = auth.uid())
    );

-- signals: same shape as reports above, but ownership is reached through
-- sources -> competitors -> target_companies (signals have no owner_id of their own — same
-- join the existing snapshots "owner read access" policy already uses), and the
-- "visible via a shared report" check looks up which report(s) bundle this signal via
-- reports.signal_ids (an array of signal ids, not a foreign key on signals).
DROP POLICY IF EXISTS "public read access" ON signals;

DROP POLICY IF EXISTS "owner read access" ON signals;
CREATE POLICY "owner read access" ON signals
    FOR SELECT USING (
        EXISTS (
            SELECT 1 FROM sources s
            JOIN competitors c ON c.id = s.competitor_id
            JOIN target_companies tc ON tc.id = c.target_company_id
            WHERE s.id = signals.source_id AND tc.owner_id = auth.uid()
        )
    );

DROP POLICY IF EXISTS "shared read access" ON signals;
CREATE POLICY "shared read access" ON signals
    FOR SELECT USING (
        EXISTS (
            SELECT 1 FROM reports r
            WHERE r.signal_ids @> ARRAY[signals.id]
            AND (r.visibility = 'public' OR is_report_shared_with_me(r.id))
        )
    );

-- Social/community signal tracking (docs/10-competitive-feature-research.md, quick win #5):
-- a new source_type scanning HN + Reddit for buying-intent chatter about a competitor
-- ("alternative to X", "switching from X"), via backend/collectors/community_collector.py.
-- The two CHECK constraints that enumerate source types were created inline (unnamed) above,
-- so Postgres auto-named them — drop by the generated name and recreate with 'community' added.
ALTER TABLE sources DROP CONSTRAINT IF EXISTS sources_source_type_check;
ALTER TABLE sources ADD CONSTRAINT sources_source_type_check
    CHECK (source_type IN ('pricing', 'feature', 'job_posting', 'news', 'community'));

ALTER TABLE dashboard_widgets DROP CONSTRAINT IF EXISTS dashboard_widgets_source_type_check;
ALTER TABLE dashboard_widgets ADD CONSTRAINT dashboard_widgets_source_type_check
    CHECK (source_type IN ('pricing', 'feature', 'job_posting', 'news', 'community'));

-- Review-site monitoring (docs/10-competitive-feature-research.md quick win #1): a new
-- source_type for a competitor's G2/Capterra/Trustpilot profile page, via
-- backend/collectors/review_collector.py.
ALTER TABLE sources DROP CONSTRAINT IF EXISTS sources_source_type_check;
ALTER TABLE sources ADD CONSTRAINT sources_source_type_check
    CHECK (source_type IN ('pricing', 'feature', 'job_posting', 'news', 'community', 'review'));

ALTER TABLE dashboard_widgets DROP CONSTRAINT IF EXISTS dashboard_widgets_source_type_check;
ALTER TABLE dashboard_widgets ADD CONSTRAINT dashboard_widgets_source_type_check
    CHECK (source_type IN ('pricing', 'feature', 'job_posting', 'news', 'community', 'review'));

-- Raw diff view (docs/10-competitive-feature-research.md quick win #2): the report page shows
-- a signal's old/new snapshot content next to the LLM summary. snapshots previously had only
-- the owner-scoped "owner read access" policy above, which would silently return nothing for
-- anyone viewing a report via a public link or an email invite — the same class of RLS gap
-- docs/decisions.md's 2026-09-10 entry already found and fixed once for reports/signals, so
-- fixed the same way here rather than repeat it: mirror signals' "shared read access" policy,
-- reached via the signal that references this snapshot as its old or new side.
DROP POLICY IF EXISTS "shared read access" ON snapshots;
CREATE POLICY "shared read access" ON snapshots
    FOR SELECT USING (
        EXISTS (
            SELECT 1 FROM signals sig
            JOIN reports r ON r.signal_ids @> ARRAY[sig.id]
            WHERE (sig.old_snapshot_id = snapshots.id OR sig.new_snapshot_id = snapshots.id)
            AND (r.visibility = 'public' OR is_report_shared_with_me(r.id))
        )
    );

-- Widget Studio expansion (2026-09-14, user request): more than a feed/bar/line choice, and
-- an explicit "what to break the chart down by" control instead of the old implicit rule
-- (frontend/components/WidgetCard.tsx used to always group by source_type when a single
-- competitor was picked, else by competitor — group_by makes that a real, visible choice).
-- `display`'s CHECK constraint was created inline (unnamed) in the original CREATE TABLE, so
-- Postgres auto-named it — drop by the generated name and recreate with the wider set.
ALTER TABLE dashboard_widgets DROP CONSTRAINT IF EXISTS dashboard_widgets_display_check;
ALTER TABLE dashboard_widgets ADD CONSTRAINT dashboard_widgets_display_check
    CHECK (display IN ('feed', 'bar', 'column', 'line', 'area', 'stacked_bar', 'donut', 'table', 'stat', 'heatmap', 'sparklines'));

-- NULL = auto (mirrors the old implicit rule, for any widget row saved before this column
-- existed): source_type when scoped to one competitor, competitor otherwise.
ALTER TABLE dashboard_widgets ADD COLUMN IF NOT EXISTS group_by TEXT
    CHECK (group_by IN ('competitor', 'source_type', 'priority', 'week'));

-- "General / full overview" source type (user request, 2026-09-14): a catch-all source for
-- founders who want the whole competitor tracked, not one specific page category — same
-- generic whole-page-text collector as pricing/feature (backend/collectors/general_collector.py),
-- left for the analyst LLM to describe whatever actually changed rather than being scoped to
-- one topic.
ALTER TABLE sources DROP CONSTRAINT IF EXISTS sources_source_type_check;
ALTER TABLE sources ADD CONSTRAINT sources_source_type_check
    CHECK (source_type IN ('pricing', 'feature', 'job_posting', 'news', 'community', 'review', 'general'));

ALTER TABLE dashboard_widgets DROP CONSTRAINT IF EXISTS dashboard_widgets_source_type_check;
ALTER TABLE dashboard_widgets ADD CONSTRAINT dashboard_widgets_source_type_check
    CHECK (source_type IN ('pricing', 'feature', 'job_posting', 'news', 'community', 'review', 'general'));

-- Optional "track my own company too" (user request, 2026-09-14): a competitor row can
-- represent the target company itself rather than an actual competitor — same pipeline,
-- same sources/signals shape, purely a UI-facing flag (a "Your company" badge, and a
-- distinguishable entry in the widget comparison picker) so it never gets confused for a
-- real threat in report language. Opt-in per company; most rows stay false.
ALTER TABLE competitors ADD COLUMN IF NOT EXISTS is_self BOOLEAN NOT NULL DEFAULT false;

-- Multi-competitor comparison widgets (user request, 2026-09-14): a widget used to scope to
-- exactly one competitor (or all). competitor_ids lets it scope to a hand-picked set (e.g.
-- "my own company" + "Competitor 1" + "Competitor 2") for real side-by-side comparison charts.
-- NULL/empty = all competitors, same as before. The old singular `competitor_id` column is
-- left as-is for any pre-existing rows; new widgets are written via competitor_ids only.
ALTER TABLE dashboard_widgets ADD COLUMN IF NOT EXISTS competitor_ids UUID[];

-- Delete-company support (user request, 2026-09-14): none of these FKs cascaded (only
-- dashboard_widgets did, from the original schema), so deleting a target_company row failed
-- with a foreign-key violation the moment it had any competitors/reports. Widened the whole
-- chain so one delete on target_companies actually removes everything under it. Constraint
-- names below are Postgres's own default naming (`<table>_<column>_fkey`) for the inline
-- REFERENCES clauses in the original CREATE TABLE statements — dropped and recreated the
-- same way the CHECK-constraint migrations above do.
ALTER TABLE competitors DROP CONSTRAINT IF EXISTS competitors_target_company_id_fkey;
ALTER TABLE competitors ADD CONSTRAINT competitors_target_company_id_fkey
    FOREIGN KEY (target_company_id) REFERENCES target_companies(id) ON DELETE CASCADE;

ALTER TABLE sources DROP CONSTRAINT IF EXISTS sources_competitor_id_fkey;
ALTER TABLE sources ADD CONSTRAINT sources_competitor_id_fkey
    FOREIGN KEY (competitor_id) REFERENCES competitors(id) ON DELETE CASCADE;

ALTER TABLE snapshots DROP CONSTRAINT IF EXISTS snapshots_source_id_fkey;
ALTER TABLE snapshots ADD CONSTRAINT snapshots_source_id_fkey
    FOREIGN KEY (source_id) REFERENCES sources(id) ON DELETE CASCADE;

ALTER TABLE signals DROP CONSTRAINT IF EXISTS signals_source_id_fkey;
ALTER TABLE signals ADD CONSTRAINT signals_source_id_fkey
    FOREIGN KEY (source_id) REFERENCES sources(id) ON DELETE CASCADE;

-- old/new snapshot references: SET NULL rather than CASCADE. A signal's own row is already
-- removed via the source_id cascade above whenever its source goes away, so this only matters
-- if a snapshot is ever deleted independently of its signal — not something the app does
-- today, but SET NULL is the semantically correct default regardless: losing a snapshot
-- shouldn't be able to cascade-delete a signal that merely references it.
ALTER TABLE signals DROP CONSTRAINT IF EXISTS signals_old_snapshot_id_fkey;
ALTER TABLE signals ADD CONSTRAINT signals_old_snapshot_id_fkey
    FOREIGN KEY (old_snapshot_id) REFERENCES snapshots(id) ON DELETE SET NULL;

ALTER TABLE signals DROP CONSTRAINT IF EXISTS signals_new_snapshot_id_fkey;
ALTER TABLE signals ADD CONSTRAINT signals_new_snapshot_id_fkey
    FOREIGN KEY (new_snapshot_id) REFERENCES snapshots(id) ON DELETE SET NULL;

ALTER TABLE reports DROP CONSTRAINT IF EXISTS reports_target_company_id_fkey;
ALTER TABLE reports ADD CONSTRAINT reports_target_company_id_fkey
    FOREIGN KEY (target_company_id) REFERENCES target_companies(id) ON DELETE CASCADE;
-- report_shares already cascades off reports.id (see its own CREATE TABLE above), so this
-- chain reaches it transitively — no separate change needed there.

-- Chat history persistence (Phase 3 of the chat feature, 2026-09-15): survives a page refresh
-- and gives the rate limit below something durable to count. `subject_id` is a report_id or a
-- target_company_id depending on `scope` — not a real FK, since it points to two different
-- tables, same tradeoff docs/decisions.md already accepted for other polymorphic-ish lookups.
-- Only the backend (its own DATABASE_URL connection, bypassing RLS — same as how it writes
-- reports/signals) ever INSERTs here; the RLS policy below only needs to cover SELECT.
CREATE TABLE chat_messages (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    scope TEXT NOT NULL CHECK (scope IN ('report', 'company')),
    subject_id UUID NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    content TEXT NOT NULL,
    created_at TIMESTAMPTZ DEFAULT now()
);
CREATE INDEX ON chat_messages (scope, subject_id, created_at);

ALTER TABLE chat_messages ENABLE ROW LEVEL SECURITY;

-- Mirrors each scope's own visibility rule exactly: report scope reuses the owner/shared/public
-- check from reports' and snapshots' own policies (see is_report_shared_with_me above); company
-- scope reuses target_companies' owner-only rule (no sharing for companies).
CREATE POLICY "owner or shared read access" ON chat_messages
    FOR SELECT USING (
        (scope = 'report' AND EXISTS (
            SELECT 1 FROM reports r
            JOIN target_companies tc ON tc.id = r.target_company_id
            WHERE r.id = chat_messages.subject_id
            AND (r.visibility = 'public' OR is_report_shared_with_me(r.id) OR tc.owner_id = auth.uid())
        ))
        OR
        (scope = 'company' AND EXISTS (
            SELECT 1 FROM target_companies tc
            WHERE tc.id = chat_messages.subject_id AND tc.owner_id = auth.uid()
        ))
    );

-- chat_messages.subject_id isn't a real FK (it points to reports OR target_companies
-- depending on scope — can't be one column with one FK), so the ON DELETE CASCADE chain above
-- never reaches it: deleting a company/report used to leave its chat history behind as orphan
-- rows forever (found 2026-09-15, right after shipping chat persistence). Triggers close that
-- gap the same way the FK cascades close it for every other table, regardless of whether the
-- delete comes from the frontend's direct Supabase call (DeleteCompanyButton.tsx) or anywhere else.
-- Bug found in QA (2026-09-15): these two functions were originally declared without SECURITY
-- DEFINER, so they ran as SECURITY INVOKER — the privileges of whoever triggered the parent
-- DELETE. Since chat_messages has RLS enabled with only a SELECT policy (no DELETE policy), the
-- DELETE inside each trigger silently matched zero rows under RLS whenever the parent delete came
-- through the normal owner-authenticated/anon-key path (i.e. every real delete from the app) —
-- no error, just orphaned rows left behind forever. Same class of bypass-RLS-internally problem
-- is_report_shared_with_me() above already had to solve; fixed the same way.
CREATE OR REPLACE FUNCTION delete_chat_messages_for_company() RETURNS TRIGGER AS $$
BEGIN
    DELETE FROM chat_messages WHERE scope = 'company' AND subject_id = OLD.id;
    RETURN OLD;
END;
$$ LANGUAGE plpgsql SECURITY DEFINER SET search_path = public;

DROP TRIGGER IF EXISTS trg_delete_chat_messages_for_company ON target_companies;
CREATE TRIGGER trg_delete_chat_messages_for_company
    AFTER DELETE ON target_companies
    FOR EACH ROW EXECUTE FUNCTION delete_chat_messages_for_company();

CREATE OR REPLACE FUNCTION delete_chat_messages_for_report() RETURNS TRIGGER AS $$
BEGIN
    DELETE FROM chat_messages WHERE scope = 'report' AND subject_id = OLD.id;
    RETURN OLD;
END;
$$ LANGUAGE plpgsql SECURITY DEFINER SET search_path = public;

DROP TRIGGER IF EXISTS trg_delete_chat_messages_for_report ON reports;
CREATE TRIGGER trg_delete_chat_messages_for_report
    AFTER DELETE ON reports
    FOR EACH ROW EXECUTE FUNCTION delete_chat_messages_for_report();

-- Pipeline run status (2026-11-17): "Run report now" used to wait for the whole run inside one
-- HTTP request, which outlived the frontend's serverless request limit (the user saw "Run
-- failed" while the run carried on). The backend now claims the company, runs in the
-- background, and records the outcome here; the frontend polls it. The atomic claim also
-- stops a double-click from running the same company twice at once. See backend/main.py's
-- claim_run(). Readable by the owner through target_companies' existing owner policy.
ALTER TABLE target_companies ADD COLUMN IF NOT EXISTS run_status TEXT
    CHECK (run_status IN ('running', 'done', 'skipped', 'failed'));
ALTER TABLE target_companies ADD COLUMN IF NOT EXISTS run_started_at TIMESTAMPTZ;
ALTER TABLE target_companies ADD COLUMN IF NOT EXISTS run_finished_at TIMESTAMPTZ;

-- Market data (2026-11-17): stock prices for public competitors and funding/valuation history
-- for private ones, shown in the company page's Market section (backend/market/). Prices are
-- fetched live and cached in the backend, so only the ticker is stored; funding rounds are
-- extracted from web search, each with the URL it came from, and replaced on every refresh.
ALTER TABLE competitors ADD COLUMN IF NOT EXISTS stock_ticker TEXT;
ALTER TABLE competitors ADD COLUMN IF NOT EXISTS funding_checked_at TIMESTAMPTZ;

CREATE TABLE IF NOT EXISTS funding_rounds (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    competitor_id UUID NOT NULL REFERENCES competitors(id) ON DELETE CASCADE,
    round TEXT NOT NULL,
    announced_on DATE,
    amount_usd DOUBLE PRECISION CHECK (amount_usd > 0),
    valuation_usd DOUBLE PRECISION CHECK (valuation_usd > 0),
    investors TEXT,
    source_url TEXT NOT NULL,
    created_at TIMESTAMPTZ DEFAULT now()
);
CREATE INDEX IF NOT EXISTS funding_rounds_competitor_idx ON funding_rounds (competitor_id);

-- Written only by the backend (its own DATABASE_URL connection bypasses RLS); owners read
-- their own competitors' rounds — same ownership join as the sources policy above.
ALTER TABLE funding_rounds ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS "owner read access" ON funding_rounds;
CREATE POLICY "owner read access" ON funding_rounds
    FOR SELECT USING (
        EXISTS (
            SELECT 1 FROM competitors c
            JOIN target_companies tc ON tc.id = c.target_company_id
            WHERE c.id = funding_rounds.competitor_id AND tc.owner_id = auth.uid()
        )
    );

-- Widget wall (2026-11-18): each widget remembers its size on the grid; "general" was missing
-- from the widget signal-type filter (saving a "General overview" widget failed); and a
-- new "price_comparison" display, backed by price_plans below.
ALTER TABLE dashboard_widgets ADD COLUMN IF NOT EXISTS size TEXT NOT NULL DEFAULT 'medium';
ALTER TABLE dashboard_widgets DROP CONSTRAINT IF EXISTS dashboard_widgets_size_check;
ALTER TABLE dashboard_widgets ADD CONSTRAINT dashboard_widgets_size_check
    CHECK (size IN ('small', 'medium', 'large'));
ALTER TABLE dashboard_widgets DROP CONSTRAINT IF EXISTS dashboard_widgets_source_type_check;
ALTER TABLE dashboard_widgets ADD CONSTRAINT dashboard_widgets_source_type_check
    CHECK (source_type IN ('pricing', 'feature', 'job_posting', 'news', 'community', 'review', 'general'));
ALTER TABLE dashboard_widgets DROP CONSTRAINT IF EXISTS dashboard_widgets_display_check;
ALTER TABLE dashboard_widgets ADD CONSTRAINT dashboard_widgets_display_check
    CHECK (display IN ('feed', 'bar', 'column', 'line', 'area', 'stacked_bar', 'donut', 'table', 'stat',
                       'heatmap', 'sparklines', 'price_comparison'));

-- Real plan prices, extracted by the LLM from each competitor's latest pricing-page snapshot
-- (backend/market/pricing.py). Replaced whenever that page's content changes; source_hash is
-- the snapshot content hash the rows came from, so an unchanged page isn't re-extracted.
CREATE TABLE IF NOT EXISTS price_plans (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    competitor_id UUID NOT NULL REFERENCES competitors(id) ON DELETE CASCADE,
    source_id UUID NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    plan TEXT NOT NULL,
    -- NULL price = not listed ("Contact sales" / custom).
    price DOUBLE PRECISION CHECK (price >= 0),
    -- ISO code when the page makes it clear, NULL when it doesn't (never guessed).
    currency TEXT,
    -- 'month' | 'year' | 'one_time' | NULL; monthly_price is price per month for comparison.
    billing_period TEXT,
    monthly_price DOUBLE PRECISION CHECK (monthly_price >= 0),
    -- What the price is per: 'seat', 'user', 'session', ... ; NULL = flat.
    unit TEXT,
    position INTEGER NOT NULL DEFAULT 0,
    source_hash TEXT NOT NULL,
    extracted_at TIMESTAMPTZ DEFAULT now()
);
CREATE INDEX IF NOT EXISTS price_plans_competitor_idx ON price_plans (competitor_id);

ALTER TABLE price_plans ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS "owner read access" ON price_plans;
CREATE POLICY "owner read access" ON price_plans
    FOR SELECT USING (
        EXISTS (
            SELECT 1 FROM competitors c
            JOIN target_companies tc ON tc.id = c.target_company_id
            WHERE c.id = price_plans.competitor_id AND tc.owner_id = auth.uid()
        )
    );

-- Chat is private to each person (2026-12-10, find.md #5/#6). Before this, the backend fed a
-- report's chat history from ALL viewers into the AI for the next viewer, and the owner saw
-- every visitor's questions. Each message now records who asked; the backend only ever loads
-- that person's own history, and each person can read only their own messages.
-- Existing rows predate user_id: they're attributed to the company owner, who could already
-- see all of them (so nothing becomes newly visible to anyone).
-- (Text values use $$...$$ quoting so this block survives being pasted into Supabase.)
ALTER TABLE chat_messages ADD COLUMN IF NOT EXISTS user_id UUID REFERENCES auth.users(id) ON DELETE CASCADE;
UPDATE chat_messages cm SET user_id = tc.owner_id
    FROM target_companies tc
    WHERE cm.user_id IS NULL AND cm.scope = $$company$$ AND tc.id = cm.subject_id;
UPDATE chat_messages cm SET user_id = tc.owner_id
    FROM reports r JOIN target_companies tc ON tc.id = r.target_company_id
    WHERE cm.user_id IS NULL AND cm.scope = $$report$$ AND r.id = cm.subject_id;
CREATE INDEX IF NOT EXISTS chat_messages_user_idx ON chat_messages (user_id, created_at);

DROP POLICY IF EXISTS "owner or shared read access" ON chat_messages;
DROP POLICY IF EXISTS "own messages only" ON chat_messages;
CREATE POLICY "own messages only" ON chat_messages
    FOR SELECT USING (user_id = auth.uid());

-- Run heartbeat (2026-12-10, find.md #16/#17). A run writes run_heartbeat_at every minute while
-- it's alive; one with no heartbeat for 5 minutes is treated as dead (its instance was shut
-- down) and may be started again, instead of blocking "Run now" for 45 minutes. A slow but
-- alive run keeps beating, so it's never claimed twice. run_id identifies the current run, so
-- an older run that finally ends can't overwrite a newer run's status.
ALTER TABLE target_companies ADD COLUMN IF NOT EXISTS run_heartbeat_at TIMESTAMPTZ;
ALTER TABLE target_companies ADD COLUMN IF NOT EXISTS run_id UUID;

-- Market data upkeep (2026-12-11, find.md #26/#28).
-- prices_checked_hash: the snapshot hash of a pricing page whose extraction found no plans,
-- so the same page isn't sent to the AI again on every run. A changed page is tried again.
ALTER TABLE sources ADD COLUMN IF NOT EXISTS prices_checked_hash TEXT;
-- ticker_auto: the ticker was filled in by a funding lookup, not typed by the founder, so a
-- later lookup may correct it. Any change a signed-in user makes through the app (the
-- authenticated/anon API roles) marks it as theirs, and it's never replaced automatically.
ALTER TABLE competitors ADD COLUMN IF NOT EXISTS ticker_auto BOOLEAN NOT NULL DEFAULT false;
-- ticker_cleared: the founder removed the ticker, so lookups must not fill it in again.
ALTER TABLE competitors ADD COLUMN IF NOT EXISTS ticker_cleared BOOLEAN NOT NULL DEFAULT false;
CREATE OR REPLACE FUNCTION mark_ticker_user_set() RETURNS trigger LANGUAGE plpgsql AS $fn$
BEGIN
    IF current_user IN ($$authenticated$$, $$anon$$) AND NEW.stock_ticker IS DISTINCT FROM OLD.stock_ticker THEN
        NEW.ticker_auto := false;
        NEW.ticker_cleared := NEW.stock_ticker IS NULL;
    END IF;
    RETURN NEW;
END
$fn$;
DROP TRIGGER IF EXISTS competitors_ticker_user_set ON competitors;
CREATE TRIGGER competitors_ticker_user_set BEFORE UPDATE ON competitors
    FOR EACH ROW EXECUTE FUNCTION mark_ticker_user_set();

-- Audit trail and per-user limits (2026-12-11, find.md #25/#37).
-- audit_events records who ran, shared or deleted what. Users can read their own rows and
-- nothing else; nobody writes to it directly (no insert/update/delete policy), so a user can't
-- erase their history or reset a limit. Rows come only from record_action() and the triggers
-- below, which run as the table owner.
CREATE TABLE IF NOT EXISTS audit_events (
    id BIGSERIAL PRIMARY KEY,
    user_id UUID REFERENCES auth.users(id) ON DELETE SET NULL,
    action TEXT NOT NULL,
    subject_id UUID,
    detail JSONB,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS audit_events_user_action_idx ON audit_events (user_id, action, created_at);
ALTER TABLE audit_events ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS "own events" ON audit_events;
CREATE POLICY "own events" ON audit_events FOR SELECT USING (user_id = auth.uid());

-- How many times per hour one user may start each expensive action (each is paid web search
-- and/or AI calls). NULL = not a known action.
CREATE OR REPLACE FUNCTION action_limit_per_hour(p_action TEXT) RETURNS INTEGER
LANGUAGE sql IMMUTABLE AS $fn$
    SELECT CASE p_action
        WHEN $$discover_competitors$$ THEN 10
        WHEN $$discover_sources$$ THEN 60
        WHEN $$funding$$ THEN 60
        WHEN $$prices$$ THEN 60
        WHEN $$run$$ THEN 10
    END
$fn$;

-- Called by the frontend's API routes before an expensive action: true (and the action is
-- recorded) if the signed-in user is under the hourly limit, false otherwise.
CREATE OR REPLACE FUNCTION record_action(p_action TEXT, p_subject UUID DEFAULT NULL) RETURNS BOOLEAN
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $fn$
DECLARE
    uid UUID := auth.uid();
    max_per_hour INTEGER := action_limit_per_hour(p_action);
    used INTEGER;
BEGIN
    IF max_per_hour IS NULL THEN
        RAISE EXCEPTION USING MESSAGE = format($$unknown action %s$$, p_action);
    END IF;
    IF uid IS NULL OR is_demo_user() THEN
        RETURN false;  -- signed out, or the shared demo account (no paid actions)
    END IF;
    -- Two requests at once must not both see "one left".
    PERFORM pg_advisory_xact_lock(hashtext(uid::text || p_action));
    SELECT count(*) INTO used FROM audit_events
        WHERE user_id = uid AND action = p_action AND created_at > now() - make_interval(hours => 1);
    IF used >= max_per_hour THEN
        RETURN false;
    END IF;
    INSERT INTO audit_events (user_id, action, subject_id) VALUES (uid, p_action, p_subject);
    RETURN true;
END
$fn$;

CREATE OR REPLACE FUNCTION audit_report_share() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $fn$
BEGIN
    IF TG_OP = $$INSERT$$ THEN
        INSERT INTO audit_events (user_id, action, subject_id, detail)
            VALUES (auth.uid(), $$share_report$$, NEW.report_id, jsonb_build_object($$email$$, NEW.email));
        RETURN NEW;
    END IF;
    INSERT INTO audit_events (user_id, action, subject_id, detail)
        VALUES (auth.uid(), $$unshare_report$$, OLD.report_id, jsonb_build_object($$email$$, OLD.email));
    RETURN OLD;
END
$fn$;
DROP TRIGGER IF EXISTS report_shares_audit ON report_shares;
CREATE TRIGGER report_shares_audit AFTER INSERT OR DELETE ON report_shares
    FOR EACH ROW EXECUTE FUNCTION audit_report_share();

CREATE OR REPLACE FUNCTION audit_report_visibility() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $fn$
BEGIN
    IF NEW.visibility IS DISTINCT FROM OLD.visibility THEN
        INSERT INTO audit_events (user_id, action, subject_id, detail)
            VALUES (auth.uid(), $$report_visibility$$, NEW.id,
                    jsonb_build_object($$from$$, OLD.visibility, $$to$$, NEW.visibility));
    END IF;
    RETURN NEW;
END
$fn$;
DROP TRIGGER IF EXISTS reports_visibility_audit ON reports;
CREATE TRIGGER reports_visibility_audit AFTER UPDATE OF visibility ON reports
    FOR EACH ROW EXECUTE FUNCTION audit_report_visibility();

CREATE OR REPLACE FUNCTION audit_company_delete() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $fn$
BEGIN
    INSERT INTO audit_events (user_id, action, subject_id, detail)
        VALUES (auth.uid(), $$delete_company$$, OLD.id, jsonb_build_object($$name$$, OLD.name));
    RETURN OLD;
END
$fn$;
DROP TRIGGER IF EXISTS target_companies_delete_audit ON target_companies;
CREATE TRIGGER target_companies_delete_audit BEFORE DELETE ON target_companies
    FOR EACH ROW EXECUTE FUNCTION audit_company_delete();

-- Demo mode (2026-12-11, find.md section 8): one shared, read-only demo account.
-- profiles.is_demo marks it. Set it by hand in the SQL editor (or with backend/db/demo_seed.py);
-- nobody can set or clear it on their own profile, or "Try the demo" could sign visitors into
-- someone's own account.
ALTER TABLE profiles ADD COLUMN IF NOT EXISTS is_demo BOOLEAN NOT NULL DEFAULT false;

CREATE OR REPLACE FUNCTION is_demo_user() RETURNS BOOLEAN
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public AS $fn$
    SELECT coalesce((SELECT is_demo FROM profiles WHERE id = auth.uid()), false)
$fn$;

-- Restrictive policies are ANDed with the existing ones: ordinary owners keep full access,
-- the demo account can still read its own data, and every write it attempts is refused, even
-- a direct Supabase call from the browser. (The API routes also refuse it, with a 403.)
DO $do$
DECLARE
    t TEXT;
BEGIN
    FOREACH t IN ARRAY ARRAY[$$target_companies$$, $$competitors$$, $$sources$$, $$dashboard_widgets$$,
                             $$report_shares$$, $$reports$$, $$profiles$$]
    LOOP
        EXECUTE format($$DROP POLICY IF EXISTS "demo cannot insert" ON %I$$, t);
        EXECUTE format($$CREATE POLICY "demo cannot insert" ON %I AS RESTRICTIVE FOR INSERT WITH CHECK (NOT is_demo_user())$$, t);
        EXECUTE format($$DROP POLICY IF EXISTS "demo cannot update" ON %I$$, t);
        EXECUTE format($$CREATE POLICY "demo cannot update" ON %I AS RESTRICTIVE FOR UPDATE USING (NOT is_demo_user())$$, t);
        EXECUTE format($$DROP POLICY IF EXISTS "demo cannot delete" ON %I$$, t);
        EXECUTE format($$CREATE POLICY "demo cannot delete" ON %I AS RESTRICTIVE FOR DELETE USING (NOT is_demo_user())$$, t);
    END LOOP;
END
$do$;

DROP POLICY IF EXISTS "is_demo is not self-service (insert)" ON profiles;
CREATE POLICY "is_demo is not self-service (insert)" ON profiles AS RESTRICTIVE FOR INSERT WITH CHECK (NOT is_demo);
DROP POLICY IF EXISTS "is_demo is not self-service (update)" ON profiles;
CREATE POLICY "is_demo is not self-service (update)" ON profiles AS RESTRICTIVE FOR UPDATE WITH CHECK (NOT is_demo);
