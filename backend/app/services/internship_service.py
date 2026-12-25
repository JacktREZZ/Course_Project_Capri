"""Business logic for the internship watcher.

Life of a search
----------------
1. Capri creates it from the chat (``start_internship_search`` tool): it is due immediately.
2. The background loop (``scheduler.run_internship_checks``) finds due searches and calls
   ``run_search``:
     * first run   -> every currently open match is stored silently ("baseline") and ONE
                      summary notification is sent, so you are never flooded;
     * later runs  -> only postings not seen before are announced.
3. After each run the next check is the next daily slot from ``internship_check_times``
   (08:00 and 20:00 by default), or sooner when every source failed or Telegram was
   unreachable, so a bad network moment costs minutes, not half a day.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import InternshipPosting, InternshipSearch
from app.services.internship_sources import JobSource, Posting
from app.services.notifier import Notifier

logger = logging.getLogger("capri.internships")

MAX_KEYWORDS = 6
MAX_LISTED = 5  # postings spelled out in one notification; the rest become "+N more"
_OPEN_LOCATIONS = ("worldwide", "anywhere", "global")


# --------------------------------------------------------------------------- matching


def fold(text: str) -> str:
    """Case- and accent-insensitive form, safe for Turkish.

    'VERİ BİLİMİ', 'Veri Bilimi' and 'veri bilimi' all fold the same, and so do 'Yazılım' and
    'yazilim' (people often type Turkish words without the special letters). Plain
    str.casefold() turns 'İ' into two characters and leaves 'ı' alone, which breaks matching.
    """
    text = text.replace("İ", "i").replace("ı", "i")
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c)).casefold()


def _norm(text: str) -> str:
    return re.sub(r"\W+", " ", fold(text)).strip()


def fingerprint(p: Posting) -> str:
    """Same company + same title = same posting, even when two sources both list it."""
    return hashlib.sha1(f"{_norm(p.company)}|{_norm(p.title)}".encode()).hexdigest()


def keyword_match(keywords: list[str], text: str) -> bool:
    haystack = fold(text)
    for kw in keywords:
        k = fold(kw).strip()
        if k and re.search(rf"(?<!\w){re.escape(k)}(?!\w)", haystack):
            return True
    return False


def location_match(search_location: str | None, p: Posting) -> bool:
    if not search_location:
        return True
    wanted, where = fold(search_location).strip(), fold(p.location)
    if wanted in where:
        return True
    # fully remote postings open to anyone also count
    return p.remote and any(word in where for word in _OPEN_LOCATIONS)


def matches(search: InternshipSearch, p: Posting) -> bool:
    return keyword_match(search.keywords, f"{p.title} {p.extra}") and location_match(search.location, p)


# --------------------------------------------------------------------------- search CRUD


def clean_keywords(field_name: str, keywords: list[str] | None) -> list[str]:
    """Field first, then the extra keywords: trimmed, de-duplicated, length-limited."""
    seen: dict[str, str] = {}
    for raw in [field_name, *(keywords or [])]:
        kw = " ".join(str(raw).split())[:50]
        if kw:
            seen.setdefault(fold(kw), kw)
    return list(seen.values())[:MAX_KEYWORDS]


def create_search(
    db: Session,
    field_name: str,
    keywords: list[str] | None,
    location: str | None,
    now: datetime,
) -> tuple[InternshipSearch, bool]:
    """Create a search (due right away). Returns (search, created); an existing active search
    for the same field is reused instead of creating a duplicate."""
    field_name = " ".join(field_name.split())[:100]
    existing = db.scalars(
        select(InternshipSearch).where(InternshipSearch.active.is_(True))
    ).all()
    for s in existing:
        if fold(s.field) == fold(field_name):
            return s, False
    search = InternshipSearch(
        field=field_name,
        keywords=clean_keywords(field_name, keywords),
        location=(location or "").strip()[:100] or None,
        next_check_at=now,
        baselined_sources=[],
    )
    db.add(search)
    db.flush()
    return search, True


def view(search: InternshipSearch) -> dict:
    """Plain-dict description used by the chat tools."""
    return {
        "id": search.id,
        "field": search.field,
        "keywords": search.keywords,
        "location": search.location,
        "last_checked_at": search.last_checked_at.isoformat() if search.last_checked_at else None,
        "next_check_at": search.next_check_at.isoformat() if search.next_check_at else None,
        "last_error": search.last_error,
        "found_so_far": len(search.postings),
        "latest": [
            {"title": p.title, "company": p.company, "location": p.location, "url": p.url}
            for p in search.postings[:5]
        ],
    }


# --------------------------------------------------------------------------- schedule


def next_check_slot(now: datetime, times: list[time]) -> datetime:
    """The first configured time of day strictly after ``now`` (today, else tomorrow)."""
    for day in (now.date(), now.date() + timedelta(days=1)):
        for t in times:
            slot = datetime.combine(day, t)
            if slot > now:
                return slot
    raise ValueError("check times must not be empty")  # unreachable: tomorrow always has a slot


def describe_times(times: list[time]) -> str:
    """[08:00, 20:00] -> '08:00 and 20:00'"""
    labels = [t.strftime("%H:%M") for t in times]
    return labels[0] if len(labels) == 1 else ", ".join(labels[:-1]) + " and " + labels[-1]


# --------------------------------------------------------------------------- running


@dataclass
class RunReport:
    search_id: int
    new: list[Posting] = field(default_factory=list)  # announced as new
    baseline: list[Posting] = field(default_factory=list)  # stored silently (already open)
    errors: dict[str, str] = field(default_factory=dict)  # source name -> error
    notified: bool = False


def _line(p: Posting) -> str:
    who = f" at {p.company}" if p.company else ""
    where = f" ({p.location})" if p.location else ""
    label = "[Job] " if p.kind == "job" else ""
    return f"{label}{p.title}{who}{where}\n{p.url}"


def _ranked(postings: list[Posting]) -> list[Posting]:
    """Internships before regular jobs, newest first within each."""
    return sorted(postings, key=lambda p: (p.kind != "job", p.posted_at or datetime.min), reverse=True)


def _count_open(postings: list[Posting]) -> str:
    jobs = sum(p.kind == "job" for p in postings)
    parts = [f"{len(postings) - jobs} matching internship(s)"] if len(postings) > jobs else []
    if jobs:
        parts.append(f"{jobs} matching job(s)")
    return " and ".join(parts)


def format_start_summary(
    search: InternshipSearch, baseline: list[Posting], times: list[time]
) -> tuple[str, str]:
    when = f"every day at {describe_times(times)}"
    if not baseline:
        return (
            f"Internship search started: {search.field}",
            f"No matching internships are open right now. I'll check {when} and alert you when one appears.",
        )
    top = _ranked(baseline)[:3]
    body = "\n\n".join(_line(p) for p in top)
    return (
        f"Internship search started: {search.field}",
        f"{_count_open(baseline)} are open right now. Top picks:\n\n{body}\n\n"
        f"I'll check {when} and alert you about new ones.",
    )


def format_new_alert(search: InternshipSearch, new: list[Posting]) -> tuple[str, str]:
    ordered = _ranked(new)
    kinds = {p.kind for p in new}
    noun = "opening" if len(kinds) > 1 else "job" if kinds == {"job"} else "internship"
    shown, rest = ordered[:MAX_LISTED], len(ordered) - MAX_LISTED
    title = (
        f"New {noun}: {search.field}"
        if len(new) == 1
        else f"{len(new)} new {noun}s: {search.field}"
    )
    body = "\n\n".join(_line(p) for p in shown)
    if rest > 0:
        body += f"\n\n…and {rest} more."
    return title, body


async def _fetch_one(source: JobSource, search: InternshipSearch):
    try:
        return source.name, await source.fetch(search), None
    except Exception as exc:  # a source must never take the run down with it
        logger.warning("Source %s failed for search %s: %s", source.name, search.id, exc)
        return source.name, None, f"{type(exc).__name__}: {exc}"


async def run_search(
    db: Session,
    search: InternshipSearch,
    sources: list[JobSource],
    notifier: Notifier,
    now: datetime,
    check_times: list[time],
    retry_minutes: int = 15,
) -> RunReport:
    """Query every source for ``search``, store what is new, notify, schedule the next run.

    Telegram is the only channel, so the notification is sent BEFORE the findings are committed:
    if it fails, everything is rolled back, the postings count as new again next time, and the
    search is retried in ``retry_minutes`` instead of the alert being lost."""
    report = RunReport(search.id)
    results = await asyncio.gather(*(_fetch_one(s, search) for s in sources))
    report.errors = {name: err for name, _, err in results if err}
    ok = [(name, posts) for name, posts, err in results if err is None and posts is not None]

    if not ok:  # nothing reachable: try again soon, keep state untouched
        search.last_error = "; ".join(report.errors.values()) or "no sources configured"
        search.next_check_at = now + timedelta(minutes=retry_minutes)
        db.commit()
        return report

    baselined = set(search.baselined_sources or [])
    first_run = not baselined
    known = set(db.scalars(select(InternshipPosting.fingerprint).where(InternshipPosting.search_id == search.id)))

    for name, postings in ok:
        silent = name not in baselined  # this source's first successful look: don't announce
        for p in postings:
            if not matches(search, p):
                continue
            fp = fingerprint(p)
            if fp in known:
                continue
            known.add(fp)
            db.add(
                InternshipPosting(
                    search_id=search.id, fingerprint=fp, source=p.source, title=p.title[:300],
                    company=p.company[:200], location=p.location[:200], url=p.url[:1000],
                    posted_at=p.posted_at, first_seen_at=now, announced=not silent,
                )
            )
            (report.baseline if silent else report.new).append(p)
        baselined.add(name)

    search.baselined_sources = sorted(baselined)  # reassign: JSON columns don't track in-place edits
    search.last_checked_at = now
    search.next_check_at = next_check_slot(now, check_times)
    search.last_error = "; ".join(f"{n}: {e}" for n, e in report.errors.items()) or None

    if first_run:
        title, message = format_start_summary(search, report.baseline, check_times)
    elif report.new:
        title, message = format_new_alert(search, report.new)
    else:
        db.commit()  # nothing to announce
        return report

    try:
        await notifier.send(title, message)
    except Exception as exc:
        db.rollback()  # forget this run's findings so they are announced next time
        report.new, report.baseline = [], []
        report.errors["notification"] = f"{type(exc).__name__}: {exc}"
        search.next_check_at = now + timedelta(minutes=retry_minutes)
        search.last_error = f"notification failed: {exc}"
        db.commit()
        logger.warning("Internship notification for search %s failed: %s", search.id, exc)
        return report
    db.commit()
    report.notified = True
    logger.info(
        "Internship search %s (%s): %d new, %d already open; notification sent",
        search.id, search.field, len(report.new), len(report.baseline),
    )
    return report


async def process_due_searches(
    db: Session,
    sources: list[JobSource],
    notifier: Notifier,
    now: datetime,
    check_times: list[time],
    retry_minutes: int = 15,
) -> list[RunReport]:
    due = db.scalars(
        select(InternshipSearch).where(
            InternshipSearch.active.is_(True),
            InternshipSearch.next_check_at.is_not(None),
            InternshipSearch.next_check_at <= now,
        )
    ).all()
    reports: list[RunReport] = []
    for search in due:
        try:
            reports.append(await run_search(db, search, sources, notifier, now, check_times, retry_minutes))
        except Exception:
            db.rollback()
            logger.exception("Internship search %s failed", search.id)
    return reports
