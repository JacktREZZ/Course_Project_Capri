from types import SimpleNamespace

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import get_job_sources, get_notifier
from app.core.config import get_settings
from app.core.database import get_db
from app.models import InternshipPosting, InternshipSearch
from app.schemas.internship import (
    InternshipPostingOut,
    InternshipSearchOut,
    RunOut,
    SourceCheckOut,
)
from app.services import internship_service
from app.services.internship_sources import JobSource
from app.services.notifier import Notifier
from app.services.reminder_service import now_local

router = APIRouter(prefix="/api/internships", tags=["internships"])


def _search_or_404(db: Session, search_id: int) -> InternshipSearch:
    search = db.get(InternshipSearch, search_id)
    if search is None:
        raise HTTPException(status_code=404, detail="Internship search not found")
    return search


@router.get("/searches", response_model=list[InternshipSearchOut])
def list_searches(db: Session = Depends(get_db)):
    counts = dict(
        db.execute(
            select(InternshipPosting.search_id, func.count()).group_by(InternshipPosting.search_id)
        ).all()
    )
    rows = db.scalars(select(InternshipSearch).order_by(InternshipSearch.id.desc())).all()
    return [
        InternshipSearchOut.model_validate(r).model_copy(update={"found_count": counts.get(r.id, 0)})
        for r in rows
    ]


@router.get("/searches/{search_id}/postings", response_model=list[InternshipPostingOut])
def list_postings(search_id: int, limit: int = Query(50, ge=1, le=200), db: Session = Depends(get_db)):
    _search_or_404(db, search_id)
    return db.scalars(
        select(InternshipPosting)
        .where(InternshipPosting.search_id == search_id)
        .order_by(InternshipPosting.first_seen_at.desc(), InternshipPosting.id.desc())
        .limit(limit)
    ).all()


@router.post("/searches/{search_id}/run", response_model=RunOut)
async def run_now(
    search_id: int,
    db: Session = Depends(get_db),
    sources: list[JobSource] = Depends(get_job_sources),
    notifier: Notifier = Depends(get_notifier),
):
    """Run one search immediately (same logic as the background loop) and report what happened,
    including per-source errors. Handy to verify that live sources work from your network."""
    search = _search_or_404(db, search_id)
    cfg = get_settings()
    report = await internship_service.run_search(
        db, search, sources, notifier, now_local(), cfg.check_times, cfg.internship_retry_minutes
    )
    return RunOut(
        new=len(report.new),
        already_open=len(report.baseline),
        errors=report.errors,
        notified=report.notified,
    )


@router.post("/test-sources", response_model=dict[str, SourceCheckOut])
async def test_sources(sources: list[JobSource] = Depends(get_job_sources)):
    """Query every source once with a generic 'intern' search and show what each returned.
    Nothing is stored and nothing is notified."""
    probe = SimpleNamespace(id=0, keywords=["intern"], location=None)
    out: dict[str, SourceCheckOut] = {}
    for src in sources:
        try:
            postings = await src.fetch(probe)
            out[src.name] = SourceCheckOut(ok=True, count=len(postings), sample=[p.title for p in postings[:3]])
        except Exception as exc:
            out[src.name] = SourceCheckOut(ok=False, error=f"{type(exc).__name__}: {exc}")
    return out
