"""Fills the shared, read-only demo account (find.md section 8) with a realistic example.

    python -m backend.db.demo_seed demo@your-domain

Create the demo login in Supabase Auth first (any password: nobody signs in with it, see
POST /demo/session in backend/main.py). This script marks it as the demo account, deletes
whatever it owned, and inserts a fixed example: one company, its own product plus three
competitors, a month of reports and changes, plan prices, funding rounds and one widget of
every kind. Safe to re-run; dates are relative to now, so re-running makes the demo look
recent again. No AI or search calls (the embeddings are computed locally), so it costs nothing.

Every company here is invented, on the reserved .example domain (never resolves), so no real
company is misrepresented and the demo never fetches anything.
"""

import hashlib
import sys
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import text
from sqlalchemy.orm import Session

from backend.db.models import (
    Competitor,
    FundingRoundRow,
    PricePlanRow,
    Report,
    Signal,
    Snapshot,
    Source,
    TargetCompany,
)
from backend.detection.change_detector import embed


class DemoUserMissing(Exception):
    """The demo login hasn't been created in Supabase Auth yet."""


COMPANY = "Northwind Tasks"

# name -> (website, is_self, {source_type: [old content, new content]}, plans, rounds)
COMPETITORS = {
    "Northwind Tasks": (
        "https://northwind.example", True,
        {
            "pricing": ["free for 3 users. team $8 per user per month. business $15 per user per month.",
                        "free for 3 users. team $8 per user per month. business $15 per user per month."],
            "feature": ["changelog: recurring tasks. calendar sync.",
                        "changelog: recurring tasks. calendar sync. new: time tracking on every task."],
        },
        [("Free", 0, "month", None), ("Team", 8, "month", "user"), ("Business", 15, "month", "user")],
        [],
    ),
    "TaskHive": (
        "https://taskhive.example", False,
        {
            "pricing": ["starter $10 per user per month. pro $18 per user per month. enterprise: contact sales.",
                        "starter $12 per user per month. pro $18 per user per month. enterprise: contact sales."],
            "feature": ["what's new: kanban boards. gantt charts.",
                        "what's new: kanban boards. gantt charts. ai task summaries for every project."],
            "job_posting": ["careers: 2 open roles. senior backend engineer. product designer.",
                            "careers: 6 open roles. senior backend engineer. product designer. "
                            "3 account executives (emea). head of sales, germany."],
            "news": ["taskhive raises series a to grow its team (points: 41)",
                     "taskhive raises series a to grow its team (points: 41) "
                     "taskhive opens berlin office (points: 77)"],
        },
        [("Starter", 12, "month", "user"), ("Pro", 18, "month", "user"), ("Enterprise", None, None, None)],
        [("Seed", 400, 2_500_000, None, "Northstar Ventures"), ("Series A", 120, 14_000_000, 70_000_000, "Bluegate Capital")],
    ),
    "Plannery": (
        "https://plannery.example", False,
        {
            "pricing": ["basic $6 per user per month. plus $11 per user per month.",
                        "basic $6 per user per month. plus $11 per user per month. "
                        "new: plannery for teams $199 per year flat for up to 25 users."],
            "feature": ["release notes: mobile app. offline mode.",
                        "release notes: mobile app. offline mode. two-way sync with northwind tasks."],
            "review": ["4.3 out of 5 from 812 reviews. users like the mobile app.",
                       "4.1 out of 5 from 905 reviews. recent reviews mention slower support."],
        },
        [("Basic", 6, "month", "user"), ("Plus", 11, "month", "user"), ("Teams", 199, "year", None)],
        [("Seed", 600, 3_000_000, None, "Harbor Angels")],
    ),
    "Orbit Boards": (
        "https://orbitboards.example", False,
        {
            "pricing": ["solo free. studio €9 per user per month. agency €19 per user per month.",
                        "solo free. studio €9 per user per month. agency €19 per user per month."],
            "feature": ["product updates: client portals. invoicing.",
                        "product updates: client portals. invoicing. retired: the free api tier."],
            "job_posting": ["jobs: customer success manager.",
                            "jobs: customer success manager. machine learning engineer. ml researcher."],
        },
        [("Solo", 0, "month", None), ("Studio", 9, "month", "user"), ("Agency", 19, "month", "user")],
        [("Series A", 300, 9_000_000, 40_000_000, "Meridian Partners")],
    ),
}

# (competitor, source_type, what changed, why it matters, suggested response, priority, verified)
CHANGES = [
    ("TaskHive", "pricing", "starter went from $10 to $12 per user per month.",
     "TaskHive's entry price is now 50% above our Team plan, which helps us with price-sensitive teams.",
     "Mention the price gap in sales calls with small teams.", "high", True),
    ("TaskHive", "job_posting", "open roles went from 2 to 6, including 3 account executives (emea) and a head of sales, germany.",
     "TaskHive is building a sales team for Europe, starting with Germany.",
     "Expect them in German deals within a quarter.", "high", True),
    ("TaskHive", "feature", "added ai task summaries for every project.",
     "AI summaries are becoming expected in this category.", None, "medium", True),
    ("TaskHive", "news", "taskhive opens berlin office (points: 77).",
     "Confirms the European push seen in their hiring.", None, "medium", True),
    ("Plannery", "pricing", "new plannery for teams plan at $199 per year flat for up to 25 users.",
     "A flat price undercuts per-user pricing, ours included, for teams of 10 or more.",
     "Consider a flat-price option for mid-size teams.", "high", True),
    ("Plannery", "feature", "added two-way sync with northwind tasks.",
     "Plannery is making it easy for our users to move to them, or to use both.", None, "medium", True),
    ("Plannery", "review", "rating fell from 4.3 to 4.1 over 905 reviews; recent reviews mention slower support.",
     "Support is becoming a weak spot for Plannery.", "Highlight our support response times.", "low", True),
    ("Orbit Boards", "feature", "retired the free api tier, and is said to be cutting prices 40% next month.",
     "Developers on the free tier may look for alternatives.", None, "medium", False),
    ("Orbit Boards", "job_posting", "now hiring a machine learning engineer and an ml researcher.",
     "Orbit Boards is starting to build AI features.", None, "low", True),
    ("Northwind Tasks", "feature", "added time tracking on every task.",
     "Your own release: it closes a gap with TaskHive's gantt charts.", None, "low", True),
]

WIDGETS = [  # (display, title, group_by, size)
    ("stat", "Changes at a glance", None, "small"),
    ("feed", "Latest changes", None, "medium"),
    ("bar", "Changes per competitor", "competitor", "medium"),
    ("column", "Changes by kind", "source_type", "medium"),
    ("donut", "Changes by priority", "priority", "small"),
    ("line", "Changes per week", "week", "medium"),
    ("area", "Activity per week", "week", "medium"),
    ("stacked_bar", "Priority mix per competitor", "competitor", "medium"),
    ("heatmap", "Where competitors are active", None, "large"),
    ("sparklines", "Weekly trend per competitor", "competitor", "medium"),
    ("table", "Every change", None, "large"),
    ("price_comparison", "Plan prices", None, "large"),
]


def _hash(content: str) -> str:
    return hashlib.sha256(content.encode()).hexdigest()


def _demo_user_id(session: Session, email: str) -> uuid.UUID:
    user_id = session.execute(
        text("SELECT id FROM auth.users WHERE lower(email) = lower(:email)"), {"email": email.strip()}
    ).scalar_one_or_none()
    if user_id is None:
        raise DemoUserMissing(f"No Supabase Auth user {email!r}: create it first, then run this again.")
    return user_id


class DemoAccountInUse(Exception):
    """The email belongs to an account with its own data that isn't the demo yet."""


def seed_demo(session: Session, email: str, force: bool = False) -> uuid.UUID:
    """Replaces everything the demo account owns with the example. Returns its company id.

    Refuses an account that owns companies but isn't already the demo, since seeding deletes
    them: a typo'd email or the wrong .env would otherwise wipe a real user. `force` overrides."""
    user_id = _demo_user_id(session, email)
    # One seed at a time, so two runs can't leave two copies of the example.
    session.execute(text("SELECT pg_advisory_xact_lock(hashtext('demo_seed'))"))
    is_demo = session.execute(text("SELECT is_demo FROM profiles WHERE id = :id"), {"id": user_id}).scalar()
    owned = session.execute(text("SELECT count(*) FROM target_companies WHERE owner_id = :id"),
                            {"id": user_id}).scalar_one()
    if owned and not is_demo and not force:
        raise DemoAccountInUse(
            f"{email} owns {owned} compan{'y' if owned == 1 else 'ies'} and isn't the demo account; "
            "seeding would delete them. Check the email, or pass --force if it really is the demo."
        )
    now = datetime.now(timezone.utc)
    session.execute(
        text("INSERT INTO profiles (id, company_name, is_demo) VALUES (:id, :name, true) "
             "ON CONFLICT (id) DO UPDATE SET is_demo = true, company_name = :name"),
        {"id": user_id, "name": COMPANY},
    )
    session.execute(text("DELETE FROM dashboard_widgets WHERE owner_id = :id"), {"id": user_id})
    session.execute(text("DELETE FROM target_companies WHERE owner_id = :id"), {"id": user_id})

    company = TargetCompany(name=COMPANY, owner_id=user_id, report_interval_days=7,
                            created_at=now - timedelta(days=30), run_status="done",
                            run_started_at=now - timedelta(days=2, minutes=4),
                            run_finished_at=now - timedelta(days=2))
    session.add(company)
    session.flush()

    sources: dict[tuple[str, str], Source] = {}
    snapshots: dict[tuple[str, str], tuple[Snapshot, Snapshot]] = {}
    competitor_ids: dict[str, uuid.UUID] = {}
    for name, (website, is_self, pages, plans, rounds) in COMPETITORS.items():
        competitor = Competitor(target_company_id=company.id, name=name, website=website, is_self=is_self,
                                funding_checked_at=now - timedelta(days=2))
        session.add(competitor)
        session.flush()
        competitor_ids[name] = competitor.id
        for source_type, (old, new) in pages.items():
            source = Source(competitor_id=competitor.id, source_type=source_type,
                            url=f"{website}/{source_type.replace('_', '-')}", status="active",
                            last_content_hash=_hash(new), last_checked_at=now - timedelta(days=2))
            session.add(source)
            session.flush()
            first = Snapshot(source_id=source.id, content=old, content_hash=_hash(old), embedding=embed(old),
                             fetched_at=now - timedelta(days=23))
            latest = first if new == old else Snapshot(source_id=source.id, content=new, content_hash=_hash(new),
                                                       embedding=embed(new), fetched_at=now - timedelta(days=3))
            session.add_all({first, latest})
            session.flush()
            sources[(name, source_type)] = source
            snapshots[(name, source_type)] = (first, latest)
        pricing = snapshots.get((name, "pricing"))
        for position, (plan, price, period, unit) in enumerate(plans):
            monthly = None if price is None else (round(price / 12, 2) if period == "year" else price)
            session.add(PricePlanRow(competitor_id=competitor.id, source_id=sources[(name, "pricing")].id, plan=plan,
                                     price=price, currency="EUR" if "€" in pages["pricing"][1] else "USD",
                                     billing_period=period, monthly_price=monthly, unit=unit, position=position,
                                     source_hash=pricing[1].content_hash))
        for round_name, days_ago, amount, valuation, investors in rounds:
            session.add(FundingRoundRow(competitor_id=competitor.id, round=round_name,
                                        announced_on=(now - timedelta(days=days_ago)).date(), amount_usd=amount,
                                        valuation_usd=valuation, investors=investors,
                                        source_url=f"https://news.example/{name.lower().replace(' ', '-')}-{round_name.lower().replace(' ', '-')}"))

    # Week 1: a baseline of every page. Weeks 2 and 3: the changes, split across two reports.
    baseline = []
    for (name, source_type), (first, _) in snapshots.items():
        baseline.append(Signal(source_id=sources[(name, source_type)].id, new_snapshot_id=first.id,
                               what_changed=f"first look at {name}'s {source_type.replace('_', ' ')} page: {first.content}",
                               why_it_matters="Baseline: what's true today, to compare future changes against.",
                               priority="low", validated=True, is_baseline=True,
                               created_at=now - timedelta(days=16)))
    changes = []
    for i, (name, source_type, what, why, response, priority, verified) in enumerate(CHANGES):
        first, latest = snapshots[(name, source_type)]
        changes.append(Signal(source_id=sources[(name, source_type)].id, old_snapshot_id=first.id,
                              new_snapshot_id=latest.id, similarity_score=0.8, what_changed=what,
                              why_it_matters=why, suggested_response=response, priority=priority,
                              validated=verified, is_baseline=False,
                              created_at=now - timedelta(days=9 if i % 2 else 2, hours=i)))
    session.add_all(baseline + changes)
    session.flush()

    reports = [
        (16, baseline, "First look at TaskHive, Plannery and Orbit Boards",
         "This first report records what each competitor offers today: their prices, features, open roles and "
         "reviews. Later reports compare against it."),
        (9, [s for s in changes if s.created_at < now - timedelta(days=5)],
         "TaskHive is hiring a European sales team",
         "TaskHive went from 2 to 6 open roles, mostly sales in Germany. Plannery added two-way sync with Northwind "
         "Tasks. Orbit Boards started hiring for machine learning."),
        (2, [s for s in changes if s.created_at >= now - timedelta(days=5)],
         "TaskHive raised prices; Plannery launched a flat-price plan",
         "TaskHive's Starter plan rose from $10 to $12 per user. Plannery's new Teams plan costs $199 a year for up "
         "to 25 users. TaskHive also opened a Berlin office and added AI summaries."),
    ]
    for days_ago, signals, headline, summary in reports:
        by_competitor: dict[str, int] = {}
        by_type: dict[str, int] = {}
        for s in signals:
            name = next(n for (n, t), src in sources.items() if src.id == s.source_id)
            source_type = next(t for (n, t), src in sources.items() if src.id == s.source_id)
            by_competitor[name] = by_competitor.get(name, 0) + 1
            by_type[source_type] = by_type.get(source_type, 0) + 1
        end = (now - timedelta(days=days_ago)).date()
        session.add(Report(target_company_id=company.id, week_start=end - timedelta(days=7), week_end=end,
                           headline=headline, executive_summary=summary, signal_ids=[s.id for s in signals],
                           chart_data={"volume_by_competitor": by_competitor, "category_breakdown": by_type},
                           visibility="private", created_at=now - timedelta(days=days_ago)))

    for position, (display, title, group_by, size) in enumerate(WIDGETS):
        session.execute(
            text("INSERT INTO dashboard_widgets (owner_id, target_company_id, display, title, group_by, size, position, "
                 "competitor_ids) VALUES (:owner, :company, :display, :title, :group_by, :size, :position, :ids)"),
            {"owner": user_id, "company": company.id, "display": display, "title": title, "group_by": group_by,
             "size": size, "position": position,
             "ids": [competitor_ids[n] for n in COMPETITORS] if display == "price_comparison" else None},
        )
    session.commit()
    return company.id


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if a != "--force"]
    if len(args) != 1:
        sys.exit("usage: python -m backend.db.demo_seed <demo login email> [--force]")
    from backend.db.session import SessionLocal

    with SessionLocal() as s:
        try:
            print(f"Demo company: {seed_demo(s, args[0], force='--force' in sys.argv)}")
        except (DemoUserMissing, DemoAccountInUse) as e:
            sys.exit(str(e))
