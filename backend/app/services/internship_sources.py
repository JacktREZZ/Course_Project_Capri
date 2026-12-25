"""Where internship postings come from.

Every source implements ``JobSource.fetch(search)`` and returns normalised ``Posting`` objects
that are internships, or regular jobs marked ``kind="job"`` (only Jooble returns those). Field/keyword and location matching happens afterwards in
``internship_service`` so all sources are judged by the same rules.

Sources
-------
* ``RemotiveSource``  – remote jobs, free, no key.
* ``ArbeitnowSource`` – mostly Germany/Europe, free, no key.
* ``JoobleSource``    – internships AND regular jobs; needs a free API key (JOOBLE_API_KEY). Covers
  the country of JOOBLE_SITE (jooble.org = USA, tr.jooble.org = Turkey).

To add a source, subclass ``HttpSource`` and implement ``fetch``; register it in
``build_sources``. A source that raises ``SourceError`` is reported and skipped for that run;
it never stops the other sources.
"""

from __future__ import annotations

import html
import logging
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from app.core.config import Settings
from app.services.telegram_notifier import protect_secret_in_httpx_logs

logger = logging.getLogger("capri.internships")

USER_AGENT = "Capri/1.0 (personal internship alerts)"
MAX_QUERY_KEYWORDS = 3  # network queries per source per run are capped by this

# "intern", "internship(s)", Turkish "staj"/"stajyer", German "Praktikum"/"Werkstudent", "trainee"
INTERNSHIP_RE = re.compile(
    r"(?<!\w)(intern(ship)?s?|stajyer\w*|staj|trainee|praktikum|werkstudent\w*)(?!\w)",
    re.IGNORECASE,
)
_TAG_RE = re.compile(r"<[^>]+>")


class SourceError(Exception):
    """A source could not be queried (network, HTTP error, unexpected payload)."""


@dataclass(frozen=True)
class Posting:
    source: str
    external_id: str
    title: str
    company: str
    location: str
    url: str
    posted_at: datetime | None = None  # naive, app-local time
    extra: str = ""  # tags/category/snippet: extra text used for keyword matching
    remote: bool = False
    kind: str = "internship"  # internship | job


# --------------------------------------------------------------------------- helpers


def clean_text(value: Any) -> str:
    """HTML -> plain text, whitespace collapsed. Safe on None/non-str."""
    if not isinstance(value, str):
        return ""
    return re.sub(r"\s+", " ", html.unescape(_TAG_RE.sub(" ", value))).strip()


def parse_time(value: Any, tz_name: str) -> datetime | None:
    """Epoch seconds or ISO-8601 string -> naive datetime in ``tz_name``. None if unparseable."""
    tz = ZoneInfo(tz_name)
    try:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return datetime.fromtimestamp(value, tz).replace(tzinfo=None)
        if isinstance(value, str) and value.strip():
            dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(tz).replace(tzinfo=None)
    except (ValueError, OverflowError, OSError):
        pass
    return None


def is_internship(title: str, *hints: Any) -> bool:
    """True if the title, or any hint string (job type, level...), says it is an internship."""
    if INTERNSHIP_RE.search(title):
        return True
    return any(isinstance(h, str) and INTERNSHIP_RE.search(h) for h in hints)


# --------------------------------------------------------------------------- base classes


class JobSource(ABC):
    name: str

    @abstractmethod
    async def fetch(self, search: Any) -> list[Posting]:
        """Return internship postings relevant to ``search`` (uses search.keywords/location)."""

    async def aclose(self) -> None:
        """Release network resources."""


class HttpSource(JobSource):
    def __init__(self, tz_name: str = "UTC", client: httpx.AsyncClient | None = None):
        self._tz = tz_name
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(15.0), headers={"User-Agent": USER_AGENT}, follow_redirects=True
        )

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def _request_json(self, method: str, url: str, **kwargs: Any) -> Any:
        try:
            resp = await self._client.request(method, url, **kwargs)
            resp.raise_for_status()
            return resp.json()
        except httpx.HTTPStatusError as exc:
            raise SourceError(f"{self.name}: HTTP {exc.response.status_code}") from None
        except httpx.HTTPError as exc:
            # never include str(exc)/URL: it can contain an API key
            raise SourceError(f"{self.name}: network error ({type(exc).__name__})") from None
        except ValueError:
            raise SourceError(f"{self.name}: response was not valid JSON") from None


# --------------------------------------------------------------------------- sources


class RemotiveSource(HttpSource):
    name = "remotive"
    URL = "https://remotive.com/api/remote-jobs"

    async def fetch(self, search: Any) -> list[Posting]:
        found: dict[str, Posting] = {}
        for kw in search.keywords[:MAX_QUERY_KEYWORDS]:
            data = await self._request_json("GET", self.URL, params={"search": kw, "limit": 50})
            jobs = data.get("jobs") if isinstance(data, dict) else None
            if not isinstance(jobs, list):
                raise SourceError("remotive: unexpected response shape")
            for j in jobs:
                if not isinstance(j, dict) or not j.get("url"):
                    continue
                title = clean_text(j.get("title"))
                if not title or not is_internship(title, j.get("job_type")):
                    continue
                tags = j.get("tags") if isinstance(j.get("tags"), list) else []
                p = Posting(
                    source=self.name,
                    external_id=str(j.get("id") or j["url"]),
                    title=title,
                    company=clean_text(j.get("company_name")),
                    location=clean_text(j.get("candidate_required_location")) or "Remote",
                    url=str(j["url"]),
                    posted_at=parse_time(j.get("publication_date"), self._tz),
                    extra=clean_text(f"{j.get('category', '')} {' '.join(map(str, tags))}"),
                    remote=True,
                )
                found.setdefault(p.external_id, p)
        return list(found.values())


class ArbeitnowSource(HttpSource):
    name = "arbeitnow"
    URL = "https://www.arbeitnow.com/api/job-board-api"
    PAGES = 3  # newest ~100 listings; the feed has no search parameter, so we filter locally

    async def fetch(self, search: Any) -> list[Posting]:
        found: dict[str, Posting] = {}
        for page in range(1, self.PAGES + 1):
            data = await self._request_json("GET", self.URL, params={"page": page})
            jobs = data.get("data") if isinstance(data, dict) else None
            if not isinstance(jobs, list):
                raise SourceError("arbeitnow: unexpected response shape")
            if not jobs:
                break
            for j in jobs:
                if not isinstance(j, dict) or not j.get("url"):
                    continue
                title = clean_text(j.get("title"))
                job_types = j.get("job_types") if isinstance(j.get("job_types"), list) else []
                if not title or not is_internship(title, *job_types):
                    continue
                tags = j.get("tags") if isinstance(j.get("tags"), list) else []
                p = Posting(
                    source=self.name,
                    external_id=str(j.get("slug") or j["url"]),
                    title=title,
                    company=clean_text(j.get("company_name")),
                    location=clean_text(j.get("location")),
                    url=str(j["url"]),
                    posted_at=parse_time(j.get("created_at"), self._tz),
                    extra=clean_text(" ".join(map(str, tags))),
                    remote=bool(j.get("remote")),
                )
                found.setdefault(p.external_id, p)
        return list(found.values())


class JoobleSource(HttpSource):
    """Jooble aggregates many job boards. Each country has its own site (``site``), and a key from one
    site may be refused by another. Free key: https://<site>/api/about"""

    name = "jooble"
    # Jooble matches text, so ask for both the English and the Turkish word for internship. The empty
    # one searches the field itself, which is what finds regular jobs.
    QUALIFIERS = ("intern", "stajyer", "")

    def __init__(
        self,
        api_key: str,
        tz_name: str = "UTC",
        client: httpx.AsyncClient | None = None,
        site: str = "jooble.org",
    ):
        super().__init__(tz_name, client)
        self._base = f"https://{site}/api/"
        self._key = api_key
        protect_secret_in_httpx_logs(api_key)  # the key is part of the URL

    async def fetch(self, search: Any) -> list[Posting]:
        found: dict[str, Posting] = {}
        for kw in search.keywords[:2]:
            for qualifier in self.QUALIFIERS:
                body = {"keywords": f"{kw} {qualifier}".strip(), "location": search.location or "", "page": "1"}
                data = await self._request_json("POST", f"{self._base}{self._key}", json=body)
                jobs = data.get("jobs") if isinstance(data, dict) else None
                if not isinstance(jobs, list):
                    raise SourceError("jooble: unexpected response shape")
                for j in jobs:
                    if not isinstance(j, dict) or not j.get("link"):
                        continue
                    title = clean_text(j.get("title"))
                    if not title:
                        continue
                    internship = is_internship(title, j.get("type"))
                    if qualifier and not internship:
                        continue  # regular jobs come from the plain field query only
                    p = Posting(
                        source=self.name,
                        external_id=str(j.get("id") or j["link"]),
                        title=title,
                        company=clean_text(j.get("company")),
                        location=clean_text(j.get("location")),
                        url=str(j["link"]),
                        posted_at=parse_time(j.get("updated"), self._tz),
                        extra=clean_text(j.get("snippet")),
                        remote="remote" in clean_text(j.get("location")).casefold(),
                        kind="internship" if internship else "job",
                    )
                    found.setdefault(p.external_id, p)
        return list(found.values())


def build_sources(settings: Settings) -> list[JobSource]:
    sources: list[JobSource] = [
        RemotiveSource(settings.app_timezone),
        ArbeitnowSource(settings.app_timezone),
    ]
    if settings.jooble_api_key:
        sources.append(JoobleSource(settings.jooble_api_key, settings.app_timezone, site=settings.jooble_site))
    else:
        logger.info("JOOBLE_API_KEY not set: Jooble (internships and jobs) disabled")
    return sources
