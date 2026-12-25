import asyncio
import json
from datetime import datetime, time, timedelta

import httpx
import pytest

from app.api.deps import get_job_sources, get_notifier
from app.core.config import Settings
from app.core.database import get_db
from app.main import app
from app.models import InternshipPosting, InternshipSearch
from app.services import internship_service as svc
from app.services.internship_sources import (
    ArbeitnowSource, JobSource, JoobleSource, Posting, RemotiveSource, SourceError,
    is_internship,
)
from app.services.notifier import Notifier

NOW = datetime(2026, 12, 8, 12, 0)
TIMES = [time(8), time(20)]  # the default: 08:00 and 20:00
KEY = "abcd1234-0000-1111-2222-secretjoobl"


def run(coro):
    return asyncio.run(coro)


def client_for(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


class Search:  # what sources need from an InternshipSearch
    def __init__(self, keywords, location=None):
        self.id, self.keywords, self.location = 1, keywords, location


# =========================================================================== sources

REMOTIVE = {"jobs": [
    {"id": 11, "url": "https://remotive.com/j/11", "title": "Data Science Intern", "company_name": "Acme",
     "category": "Data", "tags": ["python", "ml"], "job_type": "internship",
     "publication_date": "2026-12-07T10:00:00", "candidate_required_location": "Worldwide"},
    {"id": 12, "url": "https://remotive.com/j/12", "title": "Senior Data Scientist", "company_name": "Big",
     "job_type": "full_time", "publication_date": "2026-12-07T10:00:00"},
    {"id": 13, "url": "https://remotive.com/j/13", "title": "Marketing Associate", "company_name": "Zed",
     "job_type": "internship", "candidate_required_location": "USA Only"},
]}


def test_remotive_keeps_only_internships_and_normalises():
    seen = []

    def handler(req):
        seen.append(dict(req.url.params))
        return httpx.Response(200, json=REMOTIVE)

    posts = run(RemotiveSource("UTC", client_for(handler)).fetch(Search(["data science", "ml"])))
    assert sorted(p.external_id for p in posts) == ["11", "13"]  # deduped across two queries
    assert [q["search"] for q in seen] == ["data science", "ml"]
    p = next(p for p in posts if p.external_id == "11")
    assert (p.company, p.location, p.remote) == ("Acme", "Worldwide", True)
    assert "python" in p.extra and p.posted_at == datetime(2026, 12, 7, 10, 0)


def test_remotive_bad_shape_and_http_errors_are_source_errors():
    with pytest.raises(SourceError, match="unexpected"):
        run(RemotiveSource("UTC", client_for(lambda r: httpx.Response(200, json={"oops": 1}))).fetch(Search(["x"])))
    with pytest.raises(SourceError, match="HTTP 503"):
        run(RemotiveSource("UTC", client_for(lambda r: httpx.Response(503))).fetch(Search(["x"])))
    with pytest.raises(SourceError, match="not valid JSON"):
        run(RemotiveSource("UTC", client_for(lambda r: httpx.Response(200, text="<html>"))).fetch(Search(["x"])))


ARBEIT_P1 = {"data": [
    {"slug": "a-1", "title": "Praktikum Softwareentwicklung (m/w/d)", "company_name": "Firma", "location": "Berlin",
     "url": "https://arbeitnow.com/a-1", "tags": ["IT"], "job_types": [], "remote": False, "created_at": 1796600000},
    {"slug": "a-2", "title": "Backend Developer", "company_name": "Firma", "location": "Berlin",
     "url": "https://arbeitnow.com/a-2", "tags": [], "job_types": ["Internship"], "remote": True, "created_at": 1796600000},
    {"slug": "a-3", "title": "Backend Developer", "company_name": "Firma", "location": "Berlin",
     "url": "https://arbeitnow.com/a-3", "tags": [], "job_types": ["Full-time"], "remote": False, "created_at": 1796600000},
]}


def test_arbeitnow_paginates_until_empty_and_detects_internships():
    pages = []

    def handler(req):
        pages.append(req.url.params["page"])
        return httpx.Response(200, json=ARBEIT_P1 if req.url.params["page"] == "1" else {"data": []})

    posts = run(ArbeitnowSource("UTC", client_for(handler)).fetch(Search(["x"])))
    assert pages == ["1", "2"]
    assert sorted(p.external_id for p in posts) == ["a-1", "a-2"]
    assert all(p.posted_at is not None for p in posts)


JOOBLE = {"totalCount": 2, "jobs": [
    {"id": 99, "title": "Yazılım <b>Stajyeri</b>", "location": "Istanbul", "company": "Firma AŞ",
     "snippet": "Python &amp; <b>Django</b> ile çalış...", "link": "https://tr.jooble.org/desc/99",
     "type": "", "updated": "2026-12-08T08:30:00.0000000"},
    {"id": 100, "title": "Satış Müdürü", "location": "Istanbul", "link": "https://tr.jooble.org/desc/100"},
]}


def test_jooble_queries_english_and_turkish_and_cleans_html():
    bodies, urls = [], []

    def handler(req):
        bodies.append(json.loads(req.content))
        urls.append(str(req.url))
        return httpx.Response(200, json=JOOBLE)

    posts = run(JoobleSource(KEY, "UTC", client_for(handler)).fetch(Search(["software"], "Istanbul")))
    assert [b["keywords"] for b in bodies] == ["software intern", "software stajyer", "software"]
    assert bodies[0]["location"] == "Istanbul" and urls[0].endswith(f"/api/{KEY}")
    assert [(p.title, p.kind) for p in posts] == [("Yazılım Stajyeri", "internship"), ("Satış Müdürü", "job")]
    assert posts[0].extra == "Python & Django ile çalış..."


def test_jooble_takes_regular_jobs_only_from_the_plain_field_query():
    def handler(req):
        plain = json.loads(req.content)["keywords"] == "software"
        return httpx.Response(200, json={"jobs": [] if plain else JOOBLE["jobs"]})

    posts = run(JoobleSource(KEY, "UTC", client_for(handler)).fetch(Search(["software"])))
    assert [p.kind for p in posts] == ["internship"]


def test_jooble_site_is_configurable_and_validated():
    urls = []

    def handler(req):
        urls.append(str(req.url))
        return httpx.Response(200, json={"jobs": []})

    run(JoobleSource(KEY, "UTC", client_for(handler), site="tr.jooble.org").fetch(Search(["x"])))
    assert set(urls) == {f"https://tr.jooble.org/api/{KEY}"}
    assert Settings(_env_file=None, jooble_site=" TR.jooble.org ").jooble_site == "tr.jooble.org"
    for bad in ("evil.com", "https://jooble.org", "jooble.org.evil.com"):
        with pytest.raises(ValueError):
            Settings(_env_file=None, jooble_site=bad)


def test_alerts_label_jobs_and_put_internships_first():
    search = S(["software"])
    job = Posting("jooble", "1", "Software Engineer", "Acme", "Istanbul", "https://x/1", NOW, kind="job")
    intern = P("Software Intern", posted=NOW - timedelta(days=3))
    title, body = svc.format_new_alert(search, [job, intern])
    assert title == "2 new openings: software"
    assert body.index("Software Intern") < body.index("[Job] Software Engineer")
    assert svc.format_new_alert(search, [job])[0] == "New job: software"
    assert "1 matching internship(s) and 1 matching job(s) are open" in svc.format_start_summary(search, [job, intern], TIMES)[1]


def test_jooble_errors_never_leak_the_api_key():
    def boom(req):
        raise httpx.ConnectError(f"cannot connect to {req.url}", request=req)

    for handler in (boom, lambda r: httpx.Response(500)):
        with pytest.raises(SourceError) as e:
            run(JoobleSource(KEY, "UTC", client_for(handler)).fetch(Search(["x"])))
        assert KEY not in str(e.value)


def test_is_internship_word_boundaries():
    assert is_internship("Software Engineering Intern") and is_internship("Yazılım Stajyeri")
    assert is_internship("Werkstudent Marketing") and is_internship("Summer Internships 2027")
    assert not is_internship("Internal Tools Engineer") and not is_internship("International Sales")
    assert is_internship("Engineer", "Internship")  # via a hint such as job_type


# =========================================================================== matching

def P(title, company="Acme", location="Istanbul", extra="", remote=False, source="fake", posted=None, url=None):
    return Posting(source, f"{company}-{title}", title, company, location,
                   url or f"https://x/{title.replace(' ', '-')}", posted, extra, remote)


def S(keywords, location=None):
    return InternshipSearch(field=keywords[0], keywords=keywords, location=location)


def test_keyword_matching_uses_word_boundaries_and_unicode_casefold():
    assert svc.matches(S(["data science"]), P("Data Science Intern"))
    assert svc.matches(S(["veri bilimi"]), P("Veri Bilimi Stajyeri"))
    assert svc.matches(S(["veri bilimi"]), P("VERİ BİLİMİ STAJYERİ"))  # dotted capital İ
    assert svc.matches(S(["yazilim"]), P("Yazılım Stajyeri"))  # keyword typed without Turkish letters
    assert svc.matches(S(["Yazılım"]), P("YAZILIM STAJYERİ"))
    assert svc.matches(S(["machine learning"]), P("Intern", extra="ML, Machine Learning"))
    assert not svc.matches(S(["java"]), P("JavaScript Intern"))
    assert not svc.matches(S(["design"]), P("Marketing Intern"))


def test_location_filter_rules():
    ist = P("Intern", location="Istanbul, Turkey")
    assert svc.matches(S(["intern"], "istanbul"), ist)
    assert not svc.matches(S(["intern"], "Ankara"), ist)
    assert not svc.matches(S(["intern"], "Ankara"), P("Intern", location="USA Only", remote=True))
    assert svc.matches(S(["intern"], "Ankara"), P("Intern", location="Worldwide", remote=True))
    assert svc.matches(S(["intern"], None), P("Intern", location="Berlin"))


def test_location_and_dedupe_are_turkish_safe_too():
    assert svc.matches(S(["intern"], "İstanbul"), P("Intern", location="Istanbul, Turkey"))
    assert svc.matches(S(["intern"], "istanbul"), P("Intern", location="İSTANBUL"))
    assert svc.fingerprint(P("Yazılım Stajyeri", "Çalışkan AŞ")) == svc.fingerprint(P("YAZILIM STAJYERİ", "CALISKAN AS"))
    assert svc.fold("Şişli Çağdaş Öğrenci") == "sisli cagdas ogrenci"


def test_clean_keywords_puts_field_first_dedupes_and_caps():
    kws = svc.clean_keywords("Data Science", ["data science", " machine  learning ", "", "ML"] + [f"k{i}" for i in range(10)])
    assert kws[0] == "Data Science" and "machine learning" in kws and len(kws) == svc.MAX_KEYWORDS
    assert [k.casefold() for k in kws].count("data science") == 1


# =========================================================================== run logic

class FakeSource(JobSource):
    def __init__(self, name, postings=None, error=None):
        self.name, self.postings, self.error = name, postings or [], error

    async def fetch(self, search):
        if self.error:
            raise SourceError(self.error)
        return list(self.postings)


class Recorder(Notifier):
    def __init__(self):
        self.sent = []

    async def send(self, title, message):
        self.sent.append((title, message))


@pytest.fixture
def db(client):
    gen = app.dependency_overrides[get_db]()
    session = next(gen)
    yield session
    session.close()
    next(gen, None)


def new_search(db, field="Data Science", keywords=None, location=None):
    s, _ = svc.create_search(db, field, keywords or ["data science"], location, NOW)
    db.commit()
    return s


def step(db, search, sources, notifier, minutes):
    """One scheduler pass at NOW+minutes."""
    return run(svc.run_search(db, search, sources, notifier, NOW + timedelta(minutes=minutes), TIMES))


def test_first_run_is_a_silent_baseline_with_one_summary(db):
    search, rec = new_search(db), Recorder()
    src = FakeSource("fake", [P("Data Science Intern", "A"), P("Data Science Intern", "B"), P("Chef Intern", "C")])
    rep = step(db, search, [src], rec, 0)
    assert len(rep.baseline) == 2 and rep.new == []  # the chef posting doesn't match
    assert len(rec.sent) == 1
    title, msg = rec.sent[0]
    assert title == "Internship search started: Data Science" and "2 matching internship(s) are open" in msg
    assert db.query(InternshipPosting).filter_by(announced=False).count() == 2
    assert search.next_check_at == datetime(2026, 12, 8, 20, 0) and search.baselined_sources == ["fake"]


def test_empty_first_run_says_nothing_open_yet(db):
    rec = Recorder()
    step(db, new_search(db), [FakeSource("fake", [])], rec, 0)
    assert "No matching internships are open right now" in rec.sent[0][1]


def test_later_runs_announce_only_genuinely_new_postings_once(db):
    search, rec = new_search(db), Recorder()
    src = FakeSource("fake", [P("Data Science Intern", "A")])
    step(db, search, [src], rec, 0)
    rec.sent.clear()

    assert step(db, search, [src], rec, 400).notified is False and rec.sent == []  # nothing changed

    src.postings.append(P("Data Science Intern", "NewCo", posted=NOW))
    rep = step(db, search, [src], rec, 800)
    assert [p.company for p in rep.new] == ["NewCo"]
    assert rec.sent[0][0] == "New internship: Data Science" and "NewCo" in rec.sent[0][1]
    assert "https://x/Data-Science-Intern" in rec.sent[0][1]

    rec.sent.clear()
    assert step(db, search, [src], rec, 1200).notified is False  # never announced twice


def test_many_new_postings_are_batched_into_one_notification(db):
    search, rec = new_search(db), Recorder()
    src = FakeSource("fake", [])
    step(db, search, [src], rec, 0)
    rec.sent.clear()
    src.postings = [P("Data Science Intern", f"Co{i}") for i in range(8)]
    step(db, search, [src], rec, 400)
    assert len(rec.sent) == 1
    title, msg = rec.sent[0]
    assert title == "8 new internships: Data Science" and "…and 3 more." in msg


def test_same_job_from_two_sources_is_announced_once(db):
    search, rec = new_search(db), Recorder()
    a, b = FakeSource("a", []), FakeSource("b", [])
    step(db, search, [a, b], rec, 0)
    rec.sent.clear()
    a.postings = [P("Data Science Intern", "Acme", source="a")]
    b.postings = [P("Data  Science Intern", "ACME", source="b")]  # same job, different casing/spacing
    rep = step(db, search, [a, b], rec, 400)
    assert len(rep.new) == 1 and db.query(InternshipPosting).count() == 1


def test_one_failing_source_does_not_block_the_other(db):
    search, rec = new_search(db), Recorder()
    good, bad = FakeSource("good", [P("Data Science Intern")]), FakeSource("bad", error="bad: HTTP 500")
    rep = step(db, search, [good, bad], rec, 0)
    assert len(rep.baseline) == 1 and rep.errors == {"bad": "SourceError: bad: HTTP 500"}
    assert search.baselined_sources == ["good"] and "bad: HTTP 500" in search.last_error


def test_source_that_was_down_at_first_run_is_baselined_silently_later(db):
    search, rec = new_search(db), Recorder()
    good = FakeSource("good", [])
    flaky = FakeSource("flaky", error="down")
    step(db, search, [good, flaky], rec, 0)
    rec.sent.clear()
    # flaky comes back with 20 OLD postings: they must not be announced as new
    flaky.error, flaky.postings = None, [P("Data Science Intern", f"Old{i}", source="flaky") for i in range(20)]
    rep = step(db, search, [good, flaky], rec, 400)
    assert rep.new == [] and len(rep.baseline) == 20 and rec.sent == []
    # ...but a genuinely new one afterwards is
    flaky.postings.append(P("Data Science Intern", "Fresh", source="flaky"))
    assert [p.company for p in step(db, search, [good, flaky], rec, 800).new] == ["Fresh"]


def test_all_sources_failing_retries_soon_and_stays_unbaselined(db):
    search, rec = new_search(db), Recorder()
    rep = run(svc.run_search(db, search, [FakeSource("x", error="net")], rec, NOW, TIMES, retry_minutes=15))
    assert rec.sent == [] and rep.errors
    assert search.next_check_at == NOW + timedelta(minutes=15)
    assert search.baselined_sources == [] and search.last_checked_at is None
    # when the network returns, it is still treated as a first run (one summary, no flood)
    rep = step(db, search, [FakeSource("x", [P("Data Science Intern")])], rec, 20)
    assert rec.sent[0][0].startswith("Internship search started")


def test_process_due_runs_only_due_active_searches(db):
    due, later = new_search(db, "A", ["a"]), new_search(db, "B", ["b"])
    later.next_check_at = NOW + timedelta(hours=1)
    paused = new_search(db, "C", ["c"])
    paused.active = False
    db.commit()
    src = FakeSource("fake", [])
    reports = run(svc.process_due_searches(db, [src], Recorder(), NOW, TIMES))
    assert [r.search_id for r in reports] == [due.id]


# =========================================================================== chat tools

def _chat_tool(client, name, **kwargs):
    r = client.post("/api/chat", json={"message": f"call:{name}:{json.dumps(kwargs)}"})
    assert r.status_code == 200, r.text
    return r.json()


def test_chat_starts_a_search_that_is_due_immediately(client):
    _chat_tool(client, "start_internship_search", field="Data Science",
               keywords=["machine learning", "veri bilimi"], location="Istanbul")
    rows = client.get("/api/internships/searches").json()
    assert len(rows) == 1
    s = rows[0]
    assert s["field"] == "Data Science" and s["location"] == "Istanbul" and s["active"]
    assert s["keywords"][:3] == ["Data Science", "machine learning", "veri bilimi"]
    assert datetime.fromisoformat(s["next_check_at"]) <= datetime.now() + timedelta(days=1)


def test_chat_does_not_duplicate_a_field_and_rejects_empty_field(client):
    _chat_tool(client, "start_internship_search", field="Data Science")
    out = _chat_tool(client, "start_internship_search", field="data science")
    assert "'already_existed': True" in out["reply"]
    assert len(client.get("/api/internships/searches").json()) == 1
    assert "error" in _chat_tool(client, "start_internship_search", field="  ")["reply"]


def test_chat_list_check_now_and_stop(client, db):
    _chat_tool(client, "start_internship_search", field="Marketing")
    sid = client.get("/api/internships/searches").json()[0]["id"]
    assert "'field': 'Marketing'" in _chat_tool(client, "list_internship_searches")["reply"]

    s = db.get(InternshipSearch, sid)
    s.next_check_at = NOW + timedelta(days=30)
    db.commit()
    _chat_tool(client, "check_internships_now", search_id=sid)
    db.expire_all()
    assert db.get(InternshipSearch, sid).next_check_at <= datetime.now() + timedelta(seconds=5)

    _chat_tool(client, "stop_internship_search", search_id=sid)
    assert client.get("/api/internships/searches").json() == []
    assert "no internship search" in _chat_tool(client, "stop_internship_search", search_id=sid)["reply"]


# =========================================================================== API routes

def test_run_endpoint_and_postings_listing(client):
    _chat_tool(client, "start_internship_search", field="Data Science")
    sid = client.get("/api/internships/searches").json()[0]["id"]
    src, rec = FakeSource("fake", [P("Data Science Intern", "Acme")]), Recorder()
    app.dependency_overrides[get_job_sources] = lambda: [src]
    app.dependency_overrides[get_notifier] = lambda: rec

    out = client.post(f"/api/internships/searches/{sid}/run").json()
    assert out == {"new": 0, "already_open": 1, "errors": {}, "notified": True}
    assert rec.sent[0][0] == "Internship search started: Data Science"

    posts = client.get(f"/api/internships/searches/{sid}/postings").json()
    assert [(p["title"], p["company"], p["announced"]) for p in posts] == [("Data Science Intern", "Acme", False)]
    assert client.get("/api/internships/searches").json()[0]["found_count"] == 1
    assert client.get("/api/internships/searches/999/postings").status_code == 404
    assert client.post("/api/internships/searches/999/run").status_code == 404


def test_test_sources_endpoint_reports_each_source(client):
    app.dependency_overrides[get_job_sources] = lambda: [
        FakeSource("good", [P("Intern A"), P("Intern B")]), FakeSource("bad", error="bad: HTTP 500"),
    ]
    out = client.post("/api/internships/test-sources").json()
    assert out["good"] == {"ok": True, "count": 2, "error": None, "sample": ["Intern A", "Intern B"]}
    assert out["bad"]["ok"] is False and "HTTP 500" in out["bad"]["error"]


# =========================================================================== daily check times

def test_next_check_slot_picks_the_next_configured_time_of_day():
    at = lambda *a: datetime(2026, 12, *a)  # noqa: E731
    assert svc.next_check_slot(at(8, 6, 30), TIMES) == at(8, 8, 0)    # before the first slot
    assert svc.next_check_slot(at(8, 8, 0), TIMES) == at(8, 20, 0)    # exactly on a slot: the NEXT one
    assert svc.next_check_slot(at(8, 12, 0), TIMES) == at(8, 20, 0)   # between the slots
    assert svc.next_check_slot(at(8, 20, 1), TIMES) == at(9, 8, 0)    # after the last: tomorrow morning
    assert svc.next_check_slot(at(31, 23, 0), TIMES) == datetime(2027, 1, 1, 8, 0)  # across a month/year
    assert svc.next_check_slot(at(8, 12, 0), [time(9, 30)]) == at(9, 9, 30)  # a single daily time


def test_describe_times():
    assert svc.describe_times([time(8), time(20)]) == "08:00 and 20:00"
    assert svc.describe_times([time(9, 30)]) == "09:30"
    assert svc.describe_times([time(8), time(14), time(20)]) == "08:00, 14:00 and 20:00"


def test_runs_stay_on_the_daily_schedule_even_if_the_pc_was_late(db):
    search, rec = new_search(db), Recorder()
    src = FakeSource("fake", [])
    # the PC wakes up at 10:40 and runs the overdue 08:00 check: the next one is still 20:00
    run(svc.run_search(db, search, [src], rec, datetime(2026, 12, 8, 10, 40), TIMES))
    assert search.next_check_at == datetime(2026, 12, 8, 20, 0)
    run(svc.run_search(db, search, [src], rec, datetime(2026, 12, 8, 20, 0, 5), TIMES))
    assert search.next_check_at == datetime(2026, 12, 9, 8, 0)


def test_start_summary_tells_the_user_the_schedule(db):
    rec = Recorder()
    step(db, new_search(db), [FakeSource("fake", [P("Data Science Intern")])], rec, 0)
    assert "every day at 08:00 and 20:00" in rec.sent[0][1]


# =========================================================================== Telegram down: nothing is lost

class Boom(Notifier):
    async def send(self, title, message):
        raise RuntimeError("telegram unreachable")


def test_a_failed_first_summary_is_retried_not_lost(db):
    search = new_search(db)
    src = FakeSource("fake", [P("Data Science Intern", "A"), P("Data Science Intern", "B")])
    rep = run(svc.run_search(db, search, [src], Boom(), NOW, TIMES, retry_minutes=15))

    assert rep.notified is False and "telegram unreachable" in rep.errors["notification"]
    assert db.query(InternshipPosting).count() == 0  # nothing recorded, so nothing can be lost
    assert search.baselined_sources == [] and search.next_check_at == NOW + timedelta(minutes=15)
    assert "notification failed" in search.last_error

    rec = Recorder()  # Telegram is back at the retry
    rep = run(svc.run_search(db, search, [src], rec, NOW + timedelta(minutes=15), TIMES))
    assert rep.notified and len(rec.sent) == 1 and "2 matching internship(s)" in rec.sent[0][1]
    assert search.next_check_at == datetime(2026, 12, 8, 20, 0)


def test_a_failed_new_posting_alert_is_announced_at_the_retry(db):
    search, rec = new_search(db), Recorder()
    src = FakeSource("fake", [])
    step(db, search, [src], rec, 0)  # baseline
    rec.sent.clear()

    src.postings = [P("Data Science Intern", "NewCo")]
    failed = run(svc.run_search(db, search, [src], Boom(), NOW + timedelta(hours=8), TIMES))
    assert failed.notified is False and db.query(InternshipPosting).count() == 0

    retry = run(svc.run_search(db, search, [src], rec, NOW + timedelta(hours=8, minutes=15), TIMES))
    assert [p.company for p in retry.new] == ["NewCo"] and len(rec.sent) == 1
    # and once delivered it is remembered: no repeat
    assert run(svc.run_search(db, search, [src], rec, NOW + timedelta(hours=20), TIMES)).notified is False


def test_the_run_endpoint_reports_a_telegram_failure(client):
    _chat_tool(client, "start_internship_search", field="Data Science")
    sid = client.get("/api/internships/searches").json()[0]["id"]
    app.dependency_overrides[get_job_sources] = lambda: [FakeSource("fake", [P("Data Science Intern")])]
    app.dependency_overrides[get_notifier] = lambda: Boom()
    out = client.post(f"/api/internships/searches/{sid}/run").json()
    assert out["notified"] is False and "telegram unreachable" in out["errors"]["notification"]
    assert out["already_open"] == 0  # nothing was recorded
