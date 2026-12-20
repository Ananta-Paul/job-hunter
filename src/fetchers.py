"""Job portal fetchers using verified public APIs and career feeds."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import logging
import os
import re
import threading
import time
from typing import Any, Callable
from urllib.parse import quote
import xml.etree.ElementTree as ET
import requests
from bs4 import BeautifulSoup

from .models import JobRecord, strip_html

LOGGER = logging.getLogger("job_hunter")

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/html, application/xml;q=0.9, */*;q=0.8",
}


def _get_json(url: str, params: dict[str, Any] | None = None, timeout: int = 20) -> Any:
    resp = requests.get(url, headers=DEFAULT_HEADERS, params=params, timeout=timeout)
    resp.raise_for_status()
    return resp.json()


def _get_html(url: str, params: dict[str, Any] | None = None, timeout: int = 20) -> str:
    resp = requests.get(url, headers=DEFAULT_HEADERS, params=params, timeout=timeout)
    resp.raise_for_status()
    return resp.text


def fetch_ibm(cfg: dict[str, Any]) -> list[JobRecord]:
    """Fetch jobs from IBM Careers public search API."""
    if not cfg.get("enabled", True):
        return []
    jobs: list[JobRecord] = []
    size = int(cfg.get("max_per_query", 20))
    headers = {**DEFAULT_HEADERS, "Content-Type": "application/json", "Accept": "application/json"}
    for query in cfg.get("queries", ["SAP CPI"]):
        payload = {
            "appId": "careers",
            "scopes": ["careers2"],
            "_source": ["title", "url", "description", "field_keyword_05", "field_keyword_08", "field_keyword_19"],
            "query": {
                "bool": {
                    "must": [
                        {"simple_query_string": {"query": query, "fields": ["title", "description"]}}
                    ]
                }
            },
            "size": size,
        }
        resp = requests.post("https://www-api.ibm.com/search/api/v2", headers=headers, json=payload, timeout=20)
        resp.raise_for_status()
        for hit in resp.json().get("hits", {}).get("hits", []):
            src = hit.get("_source", {})
            title = (src.get("title") or "").strip()
            url = (src.get("url") or "").strip()
            if not title or not url:
                continue
            loc = src.get("field_keyword_19") or src.get("field_keyword_05") or "Global"
            jobs.append(
                JobRecord(
                    source="IBM Careers",
                    company="IBM",
                    title=title,
                    location=str(loc),
                    url=url,
                    description=strip_html(src.get("description", "")),
                    external_id=str(hit.get("_id", "")),
                )
            )
    return jobs


def fetch_amazon(cfg: dict[str, Any]) -> list[JobRecord]:
    """Fetch jobs from Amazon Jobs public JSON endpoint."""
    if not cfg.get("enabled", True):
        return []
    jobs: list[JobRecord] = []
    limit = int(cfg.get("max_per_query", 20))
    for query in cfg.get("queries", ["SAP","Backend","Frontend"]):
        data = _get_json(
            "https://www.amazon.jobs/en/search.json",
            params={"base_query": query, "result_limit": limit},
        )
        for item in data.get("jobs", []):
            title = (item.get("title") or "").strip()
            path = (item.get("job_path") or "").strip()
            if not title or not path:
                continue
            url = path if path.startswith("http") else f"https://www.amazon.jobs{path}"
            loc_parts = [p for p in [item.get("city"), item.get("country_code")] if p]
            location = item.get("location") or ", ".join(loc_parts) or "Global"
            desc = f"{item.get('description', '')} {item.get('basic_qualifications', '')}"
            jobs.append(
                JobRecord(
                    source="Amazon Jobs",
                    company=item.get("company_name") or "Amazon",
                    title=title,
                    location=location,
                    url=url,
                    description=strip_html(desc),
                    posted_at=str(item.get("posted_date", "")),
                    external_id=str(item.get("id_icims", "")),
                )
            )
    return jobs


def fetch_google(cfg: dict[str, Any]) -> list[JobRecord]:
    """Fetch jobs from Google Careers public search results HTML."""
    if not cfg.get("enabled", True):
        return []
    jobs: list[JobRecord] = []
    limit = int(cfg.get("max_per_query", 20))
    for query in cfg.get("queries", ["SAP"]):
        html = _get_html(
            "https://www.google.com/about/careers/applications/jobs/results/",
            params={"q": query},
        )
        soup = BeautifulSoup(html, "html.parser")
        seen_urls: set[str] = set()
        for link in soup.find_all("a", href=True):
            href = link["href"]
            if "jobs/results/" not in href or "ServiceLogin" in href:
                continue
            full_url = (
                href
                if href.startswith("http")
                else f"https://www.google.com/about/careers/applications/{href.lstrip('/')}"
            )
            clean_url = full_url.split("?")[0]
            if clean_url in seen_urls:
                continue
            seen_urls.add(clean_url)

            aria = (link.get("aria-label") or "").strip()
            title = aria.removeprefix("Learn more about ").strip() or link.get_text(" ", strip=True)
            if not title or title.lower() == "learn more":
                continue

            card = link.find_parent("li") or link.parent.parent
            card_text = strip_html(card.get_text(" | ", strip=True), max_len=600) if card else title
            jobs.append(
                JobRecord(
                    source="Google Careers",
                    company="Google",
                    title=title,
                    location="Global / Check listing",
                    url=clean_url,
                    description=card_text,
                )
            )
            if len(seen_urls) >= limit:
                break
    return jobs


def fetch_ltimindtree(cfg: dict[str, Any]) -> list[JobRecord]:
    """Fetch jobs from LTIMindtree SuccessFactors career portal."""
    if not cfg.get("enabled", True):
        return []
    jobs: list[JobRecord] = []
    limit = int(cfg.get("max_per_query", 25))
    for query in cfg.get("queries", ["SAP"]):
        html = _get_html("https://careers.ltm.com/search/", params={"q": query})
        soup = BeautifulSoup(html, "html.parser")
        for row in soup.select("tr.data-row")[:limit]:
            link = row.select_one("a.jobTitle-link") or row.select_one("a[href*='/job/']")
            if not link:
                continue
            title = link.get_text(" ", strip=True)
            href = link.get("href", "")
            url = href if href.startswith("http") else f"https://careers.ltm.com{href}"
            loc_el = row.select_one(".jobLocation")
            date_el = row.select_one(".jobDate")
            location = loc_el.get_text(" ", strip=True) if loc_el else "India / Global"
            posted = date_el.get_text(" ", strip=True) if date_el else ""
            jobs.append(
                JobRecord(
                    source="LTIMindtree Careers",
                    company="LTIMindtree",
                    title=title,
                    location=location,
                    url=url,
                    description=f"{title} at LTIMindtree ({location})",
                    posted_at=posted,
                )
            )
    return jobs


def fetch_greenhouse(boards: list[dict[str, str]]) -> list[JobRecord]:
    """Fetch jobs from public Greenhouse job boards for global tech MNCs."""
    jobs: list[JobRecord] = []
    for board in boards:
        company = board["company"]
        slug = board["slug"]
        data = _get_json(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs", params={"content": "true"})
        for item in data.get("jobs", []):
            title = (item.get("title") or "").strip()
            url = (item.get("absolute_url") or "").strip()
            if not title or not url:
                continue
            loc = (item.get("location") or {}).get("name") or "Global"
            jobs.append(
                JobRecord(
                    source=f"Greenhouse ({company})",
                    company=company,
                    title=title,
                    location=loc,
                    url=url,
                    description=strip_html(item.get("content", "")),
                    posted_at=str(item.get("updated_at", "")),
                    external_id=str(item.get("id", "")),
                )
            )
    return jobs


def fetch_remotive(cfg: dict[str, Any]) -> list[JobRecord]:
    """Fetch remote jobs from Remotive public API."""
    if not cfg.get("enabled", True):
        return []
    jobs: list[JobRecord] = []
    for query in cfg.get("queries", ["SAP"]):
        data = _get_json("https://remotive.com/api/remote-jobs", params={"search": query})
        for item in data.get("jobs", []):
            jobs.append(
                JobRecord(
                    source="Remotive",
                    company=item.get("company_name") or "Unknown",
                    title=item.get("title") or "",
                    location=f"Remote ({item.get('candidate_required_location') or 'Worldwide'})",
                    url=item.get("url") or "",
                    description=strip_html(item.get("description", "")),
                    posted_at=str(item.get("publication_date", "")),
                    external_id=str(item.get("id", "")),
                )
            )
    return jobs


def fetch_arbeitnow(cfg: dict[str, Any]) -> list[JobRecord]:
    """Fetch global / European / remote tech jobs from Arbeitnow API."""
    if not cfg.get("enabled", True):
        return []
    jobs: list[JobRecord] = []
    max_pages = int(cfg.get("max_pages", 2))
    for page in range(1, max_pages + 1):
        data = _get_json("https://www.arbeitnow.com/api/job-board-api", params={"page": page})
        for item in data.get("data", []):
            loc = item.get("location") or ""
            if item.get("remote"):
                loc = f"Remote / {loc}".strip(" /")
            jobs.append(
                JobRecord(
                    source="Arbeitnow",
                    company=item.get("company_name") or "Unknown",
                    title=item.get("title") or "",
                    location=loc or "Europe / Remote",
                    url=item.get("url") or "",
                    description=strip_html(item.get("description", "")),
                    posted_at=str(item.get("created_at", "")),
                    external_id=str(item.get("slug", "")),
                )
            )
    return jobs


def fetch_jobicy(cfg: dict[str, Any]) -> list[JobRecord]:
    """Fetch remote jobs from Jobicy public API."""
    if not cfg.get("enabled", True):
        return []
    jobs: list[JobRecord] = []
    for tag in cfg.get("tags", ["sap"]):
        data = _get_json("https://jobicy.com/api/v2/remote-jobs", params={"count": 30, "tag": tag})
        for item in data.get("jobs", []):
            jobs.append(
                JobRecord(
                    source="Jobicy",
                    company=item.get("companyName") or "Unknown",
                    title=item.get("jobTitle") or "",
                    location=f"Remote ({item.get('jobGeo') or 'Anywhere'})",
                    url=item.get("url") or "",
                    description=strip_html(item.get("jobDescription", "")),
                    posted_at=str(item.get("pubDate", "")),
                    external_id=str(item.get("id", "")),
                )
            )
    return jobs


def fetch_remoteok(cfg: dict[str, Any]) -> list[JobRecord]:
    """Fetch remote jobs from RemoteOK public API."""
    if not cfg.get("enabled", True):
        return []
    data = _get_json("https://remoteok.com/api")
    jobs: list[JobRecord] = []
    for item in data:
        if not isinstance(item, dict) or not item.get("position") or not item.get("url"):
            continue
        loc = item.get("location") or "Worldwide"
        jobs.append(
            JobRecord(
                source="RemoteOK",
                company=item.get("company") or "Unknown",
                title=item.get("position") or "",
                location=f"Remote ({loc})",
                url=item.get("url") or "",
                description=strip_html(item.get("description", "")),
                posted_at=str(item.get("date", "")),
                external_id=str(item.get("id", "")),
            )
        )
    return jobs


_THREAD_LOCAL = threading.local()


def _thread_session() -> requests.Session:
    """Return a per-thread requests.Session for safe connection reuse."""
    sess = getattr(_THREAD_LOCAL, "session", None)
    if sess is None:
        sess = requests.Session()
        sess.headers.update(DEFAULT_HEADERS)
        _THREAD_LOCAL.session = sess
    return sess


def _run_parallel(items: list[Any], fn: Callable[[Any], Any], max_workers: int = 8) -> list[Any]:
    """Map fn over items in parallel while preserving input order."""
    if not items:
        return []
    with ThreadPoolExecutor(max_workers=min(max_workers, len(items))) as pool:
        return list(pool.map(fn, items))


def _fetch_workday_cxs(
    *,
    source: str,
    company: str,
    host: str,
    tenant: str,
    site: str,
    cfg: dict[str, Any],
) -> list[JobRecord]:
    """Shared fetcher for Workday CXS public job search and detail endpoints."""
    if not cfg.get("enabled", True):
        return []

    base_cxs = f"https://{host}/wday/cxs/{tenant}/{site}"
    search_url = f"{base_cxs}/jobs"
    headers = {**DEFAULT_HEADERS, "Content-Type": "application/json", "Accept": "application/json"}
    limit = int(cfg.get("max_per_query", 15))
    applied_facets = cfg.get("applied_facets", {})

    session = requests.Session()
    session.headers.update(DEFAULT_HEADERS)
    candidates: dict[str, dict[str, Any]] = {}
    for query in cfg.get("queries", ["SAP CPI", "Full Stack"]):
        payload = {
            "appliedFacets": applied_facets,
            "limit": limit,
            "offset": 0,
            "searchText": query,
        }
        resp = session.post(search_url, headers=headers, json=payload, timeout=20)
        resp.raise_for_status()
        for item in resp.json().get("jobPostings", []):
            ext_path = (item.get("externalPath") or "").strip()
            title = (item.get("title") or "").strip()
            if ext_path and title and ext_path not in candidates:
                candidates[ext_path] = item

    fetch_details = bool(cfg.get("fetch_details", True))

    def _build_record(entry: tuple[str, dict[str, Any]]) -> JobRecord:
        ext_path, item = entry
        title = (item.get("title") or "").strip()
        location = (item.get("locationsText") or "").strip() or "Global"
        posted_at = str(item.get("postedOn") or "")
        url = f"https://{host}/en-US/{site}{ext_path}"
        description = f"{title} at {company} ({location})"
        ext_id = str((item.get("bulletFields") or [""])[0])

        if fetch_details:
            try:
                r = _thread_session().get(f"{base_cxs}{ext_path}", timeout=12)
                r.raise_for_status()
                detail = r.json().get("jobPostingInfo", {})
                description = strip_html(detail.get("jobDescription", "")) or description
                location = (detail.get("location") or location).strip()
                url = (detail.get("externalUrl") or url).strip()
                posted_at = str(detail.get("startDate") or posted_at)
                ext_id = str(detail.get("jobReqId") or ext_id)
            except Exception as exc:
                LOGGER.debug("%s detail fetch skipped for %s: %s", source, ext_path, exc)

        return JobRecord(
            source=source,
            company=company,
            title=title,
            location=location,
            url=url,
            description=description,
            posted_at=posted_at,
            external_id=ext_id,
        )

    return _run_parallel(list(candidates.items()), _build_record)


def fetch_accenture(cfg: dict[str, Any]) -> list[JobRecord]:
    """Fetch jobs from Accenture Workday CXS API."""
    return _fetch_workday_cxs(
        source="Accenture Careers",
        company="Accenture",
        host="accenture.wd103.myworkdayjobs.com",
        tenant="accenture",
        site="AccentureCareers",
        cfg=cfg,
    )


def fetch_pwc(cfg: dict[str, Any]) -> list[JobRecord]:
    """Fetch jobs from PwC Workday CXS API."""
    return _fetch_workday_cxs(
        source="PwC Careers",
        company="PwC",
        host="pwc.wd3.myworkdayjobs.com",
        tenant="pwc",
        site="Global_Experienced_Careers",
        cfg=cfg,
    )


def fetch_deloitte(cfg: dict[str, Any]) -> list[JobRecord]:
    """Fetch jobs from Deloitte South Asia RSS feed and Deloitte USI search."""
    if not cfg.get("enabled", True):
        return []

    jobs: list[JobRecord] = []
    limit = int(cfg.get("max_per_query", 50))
    queries = cfg.get("queries", ["SAP CPI", "Full Stack","Backend","Frontend","Developer"])

    if cfg.get("south_asia_rss", True):
        for query in queries:
            resp = requests.get(
                "https://southasiacareers.deloitte.com/services/rss/job/",
                headers=DEFAULT_HEADERS,
                params={"locale": "en_US", "keywords": query},
                timeout=20,
            )
            resp.raise_for_status()
            root = ET.fromstring(resp.text)
            for item in root.findall(".//item")[:limit]:
                title = (item.findtext("title") or "").strip()
                link = (item.findtext("link") or "").strip().split("?")[0]
                if not title or not link:
                    continue
                location = "India"
                if "(" in title and title.endswith(")"):
                    location = title.rsplit("(", 1)[-1].rstrip(")").strip() or "India"
                jobs.append(
                    JobRecord(
                        source="Deloitte South Asia RSS",
                        company="Deloitte",
                        title=title,
                        location=location,
                        url=link,
                        description=strip_html(item.findtext("description") or title),
                        posted_at=(item.findtext("pubDate") or "").strip(),
                    )
                )

    if cfg.get("usi_portal", True):
        for query in queries:
            html = _get_html(f"https://usijobs.deloitte.com/en_US/careersUSI/SearchJobs/{quote(query)}")
            soup = BeautifulSoup(html, "html.parser")
            for article in soup.select("article.article--result")[:limit]:
                link_el = article.select_one("a[href*='JobDetail']")
                if not link_el:
                    continue
                title = link_el.get_text(" ", strip=True)
                url = (link_el.get("href") or "").strip()
                if not title or not url:
                    continue
                summary = strip_html(article.get_text(" | ", strip=True), max_len=600)
                jobs.append(
                    JobRecord(
                        source="Deloitte USI Careers",
                        company="Deloitte",
                        title=title,
                        location="India (USI)",
                        url=url,
                        description=summary,
                    )
                )
    return jobs


def fetch_capgemini(cfg: dict[str, Any]) -> list[JobRecord]:
    """Fetch jobs from Capgemini public wp-json/llm/v1/jobs API."""
    if not cfg.get("enabled", True):
        return []

    size = min(50, int(cfg.get("max_per_query", 20)))
    country_code = (cfg.get("country_code") or "en-in").strip()
    candidates: dict[str, dict[str, Any]] = {}

    for query in cfg.get("queries", ["SAP", "React","Backend","Frontend"]):
        params: dict[str, Any] = {"search": query, "page": 1, "size": size}
        if country_code:
            params["country_code"] = country_code
        data = _get_json("https://www.capgemini.com/wp-json/llm/v1/jobs", params=params)
        for item in data.get("items", []):
            jid = str(item.get("id") or item.get("html_url") or "")
            if jid and jid not in candidates:
                candidates[jid] = item

    fetch_details = bool(cfg.get("fetch_details", True))

    def _build_capgemini(entry: tuple[str, dict[str, Any]]) -> JobRecord | None:
        jid, item = entry
        title = (item.get("title") or "").strip()
        url = (item.get("html_url") or "").strip()
        if not title or not url:
            return None
        location = (item.get("location") or "").strip() or "India"
        description = f"{title} at {item.get('brand') or 'Capgemini'} ({location})"

        llm_url = (item.get("llm_url") or "").strip()
        if fetch_details and llm_url:
            try:
                r = _thread_session().get(llm_url, timeout=12)
                r.raise_for_status()
                detail = r.json()
                description = strip_html(detail.get("content") or detail.get("summary") or description)
            except Exception as exc:
                LOGGER.debug("Capgemini detail fetch skipped for %s: %s", jid, exc)

        return JobRecord(
            source="Capgemini Careers",
            company=item.get("brand") or "Capgemini",
            title=title,
            location=location,
            url=url,
            description=description,
            external_id=jid,
        )

    return [j for j in _run_parallel(list(candidates.items()), _build_capgemini) if j is not None]


def fetch_kpmg(cfg: dict[str, Any]) -> list[JobRecord]:
    """Fetch jobs from KPMG India (KGS/KDN) Oracle Recruiting Cloud API."""
    if not cfg.get("enabled", True):
        return []

    site = (cfg.get("site_number") or "CX_3").strip()
    limit = int(cfg.get("max_per_query", 20))
    base_api = "https://ejgk.fa.em2.oraclecloud.com/hcmRestApi/resources/latest"
    candidates: dict[str, dict[str, Any]] = {}

    for query in cfg.get("queries", ["SAP", "React"]):
        finder = (
            f"findReqs;siteNumber={site},"
            "facetsList=LOCATIONS%3BWORK_LOCATIONS%3BWORKPLACE_TYPES%3BTITLES%3BCATEGORIES%3BORGANIZATIONS%3BPOSTING_DATES%3BFLEX_FIELDS,"
            f"limit={limit},keyword={quote(query)}"
        )
        data = _get_json(
            f"{base_api}/recruitingCEJobRequisitions",
            params={
                "onlyData": "true",
                "expand": "requisitionList.secondaryLocations,flexFieldsFacet.values",
                "finder": finder,
            },
        )
        for req_item in (data.get("items") or [{}])[0].get("requisitionList", []):
            jid = str(req_item.get("Id") or "").strip()
            if jid and jid not in candidates:
                candidates[jid] = req_item

    fetch_details = bool(cfg.get("fetch_details", True))

    def _build_kpmg(entry: tuple[str, dict[str, Any]]) -> JobRecord | None:
        jid, item = entry
        title = (item.get("Title") or "").strip()
        if not title:
            return None
        location = (item.get("PrimaryLocation") or item.get("PrimaryLocationCountry") or "India").strip()
        url = f"https://ejgk.fa.em2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/{site}/job/{jid}"
        desc_parts = [
            item.get("ShortDescriptionStr") or "",
            item.get("ExternalQualificationsStr") or "",
            item.get("ExternalResponsibilitiesStr") or "",
        ]
        description = strip_html(" ".join(p for p in desc_parts if p)) or f"{title} at KPMG ({location})"

        if fetch_details:
            try:
                r = _thread_session().get(
                    f"{base_api}/recruitingCEJobRequisitionDetails",
                    params={"onlyData": "true", "finder": f'ById;Id="{jid}",siteNumber={site}'},
                    timeout=12,
                )
                r.raise_for_status()
                det = (r.json().get("items") or [{}])[0]
                full_parts = [
                    det.get("ExternalDescriptionStr") or "",
                    det.get("ExternalResponsibilitiesStr") or "",
                    det.get("ExternalQualificationsStr") or "",
                ]
                joined = strip_html(" ".join(p for p in full_parts if p))
                if joined:
                    description = joined
            except Exception as exc:
                LOGGER.debug("KPMG detail fetch skipped for %s: %s", jid, exc)

        return JobRecord(
            source="KPMG Careers",
            company="KPMG",
            title=title,
            location=location,
            url=url,
            description=description,
            posted_at=str(item.get("PostedDate") or ""),
            external_id=jid,
        )

    return [j for j in _run_parallel(list(candidates.items()), _build_kpmg) if j is not None]


def fetch_infosys(cfg: dict[str, Any]) -> list[JobRecord]:
    """Fetch jobs from Infosys if enabled (disabled by default: Akamai WAF returns 403)."""
    if not cfg.get("enabled", False):
        return []
    return _fetch_workday_cxs(
        source="Infosys (Simplus) Careers",
        company="Infosys",
        host="infosys.wd103.myworkdayjobs.com",
        tenant="infosys",
        site=cfg.get("workday_site", "Simplus_Careers"),
        cfg=cfg,
    )


def _extract_apify_location(item: dict[str, Any]) -> str:
    loc = item.get("location")
    if isinstance(loc, dict):
        parts = [loc.get("city"), loc.get("admin1Code"), loc.get("countryName")]
        joined = ", ".join(str(p).strip() for p in parts if p)
        if joined:
            return joined
    elif isinstance(loc, str) and loc.strip():
        return loc.strip()

    locs = item.get("locations")
    if isinstance(locs, list):
        labels = [
            str(x.get("label")).strip()
            for x in locs
            if isinstance(x, dict) and x.get("label")
        ]
        if labels:
            loc_str = ", ".join(labels)
            if str(item.get("wfhType") or "") == "2" and "remote" not in loc_str.lower():
                return f"Remote / {loc_str}"
            return loc_str

    if str(item.get("wfhType") or "") == "2":
        return "Remote (India)"
    return "India"


def _extract_apify_company(item: dict[str, Any]) -> str:
    if isinstance(item.get("companyName"), str) and item["companyName"].strip():
        return item["companyName"].strip()
    comp = item.get("company")
    if isinstance(comp, dict) and comp.get("name"):
        return str(comp["name"]).strip()
    if isinstance(comp, str) and comp.strip():
        return comp.strip()
    emp = item.get("employer")
    if isinstance(emp, dict) and emp.get("name"):
        return str(emp["name"]).strip()
    return "Unknown"


def _extract_apify_description(item: dict[str, Any]) -> str:
    desc = item.get("description")
    if isinstance(desc, dict):
        raw = desc.get("full") or desc.get("short") or ""
    else:
        raw = str(desc or item.get("jobDescription") or "")

    skills = item.get("skills")
    extra_skills: list[str] = []
    if isinstance(skills, dict):
        for bucket in ("preferred", "other"):
            vals = skills.get(bucket)
            if isinstance(vals, list):
                extra_skills.extend(str(s).strip() for s in vals if s)
    elif isinstance(skills, list):
        extra_skills.extend(str(s).strip() for s in skills if s)

    text = strip_html(raw)
    if extra_skills:
        text = f"{text} Skills: {', '.join(extra_skills)}".strip()
    return text


def _normalize_apify_item(source_name: str, item: dict[str, Any]) -> JobRecord | None:
    if not isinstance(item, dict):
        return None
    title = str(item.get("title") or item.get("jobTitle") or item.get("positionName") or "").strip()
    url = str(item.get("jobUrl") or item.get("url") or item.get("applyUrl") or item.get("link") or "").strip()
    if not title or not url:
        return None

    return JobRecord(
        source=source_name,
        company=_extract_apify_company(item),
        title=title,
        location=_extract_apify_location(item),
        url=url,
        description=_extract_apify_description(item),
        posted_at=str(
            item.get("postedDate")
            or item.get("datePublished")
            or item.get("createdDateText")
            or item.get("postedTimeAgo")
            or ""
        ),
        external_id=str(item.get("id") or item.get("key") or ""),
    )


def fetch_apify(cfg: dict[str, Any]) -> list[JobRecord]:
    """Fetch jobs from configured Apify Store actors when APIFY_TOKEN is set."""
    if not cfg.get("enabled", True):
        return []
    token = os.getenv("APIFY_TOKEN", "").strip()
    if not token:
        LOGGER.info("APIFY_TOKEN not set; skipping Apify actors.")
        return []

    mode = (cfg.get("mode") or "run_async").strip().lower()
    timeout_secs = int(cfg.get("timeout_secs", 300))
    poll_interval = max(2, int(cfg.get("poll_interval_secs", 5)))
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    tasks: list[tuple[str, str, dict[str, Any] | None]] = []
    for actor_cfg in cfg.get("actors", []):
        if not actor_cfg.get("enabled", True):
            continue
        raw_actor = (actor_cfg.get("actor") or "").strip()
        if not raw_actor:
            continue
        actor_id = raw_actor.replace("/", "~")
        source_name = (actor_cfg.get("name") or raw_actor).strip()
        actor_mode = (actor_cfg.get("mode") or mode).strip().lower()
        if actor_mode == "last_dataset":
            tasks.append((source_name, actor_id, None))
        else:
            for run_input in actor_cfg.get("runs", []):
                tasks.append((source_name, actor_id, run_input))

    if not tasks:
        return []

    def _run_one(task: tuple[str, str, dict[str, Any] | None]) -> list[JobRecord]:
        source_name, actor_id, run_input = task
        try:
            sess = _thread_session()
            if run_input is None:
                resp = sess.get(
                    f"https://api.apify.com/v2/acts/{actor_id}/runs/last/dataset/items",
                    headers=headers,
                    params={"status": "SUCCEEDED", "clean": "true"},
                    timeout=30,
                )
                resp.raise_for_status()
                items = resp.json()
            else:
                # Start async run (returns immediately) then poll short HTTP requests to avoid long socket drops
                start_resp = sess.post(
                    f"https://api.apify.com/v2/acts/{actor_id}/runs",
                    headers=headers,
                    params={"timeout": timeout_secs},
                    json=run_input,
                    timeout=30,
                )
                start_resp.raise_for_status()
                run_data = (start_resp.json() or {}).get("data") or {}
                run_id = run_data.get("id")
                dataset_id = run_data.get("defaultDatasetId")
                if not run_id:
                    return []

                deadline = time.monotonic() + timeout_secs + 15
                status = str(run_data.get("status") or "RUNNING")
                while status in ("READY", "RUNNING") and time.monotonic() < deadline:
                    time.sleep(poll_interval)
                    poll_resp = sess.get(
                        f"https://api.apify.com/v2/actor-runs/{run_id}",
                        headers=headers,
                        timeout=20,
                    )
                    poll_resp.raise_for_status()
                    poll_data = (poll_resp.json() or {}).get("data") or {}
                    status = str(poll_data.get("status") or status)
                    dataset_id = poll_data.get("defaultDatasetId") or dataset_id

                if not dataset_id or status in ("FAILED", "ABORTED"):
                    LOGGER.warning("Apify run ended with status=%s (%s / %s)", status, source_name, actor_id)
                    return []

                ds_resp = sess.get(
                    f"https://api.apify.com/v2/datasets/{dataset_id}/items",
                    headers=headers,
                    params={"clean": "true"},
                    timeout=30,
                )
                ds_resp.raise_for_status()
                items = ds_resp.json()

            if not isinstance(items, list):
                return []
            out: list[JobRecord] = []
            for item in items:
                rec = _normalize_apify_item(source_name, item)
                if rec is not None:
                    out.append(rec)
            return out
        except Exception as exc:
            LOGGER.warning("Apify task failed (%s / %s): %s", source_name, actor_id, exc)
            return []

    results: list[JobRecord] = []
    for batch in _run_parallel(tasks, _run_one, max_workers=4):
        results.extend(batch)
    return results


def is_within_max_age(posted_at: str, max_age_hours: int, now: datetime | None = None) -> bool:
    """Return True if posted_at is missing/unparseable or within `max_age_hours` of now."""
    if max_age_hours <= 0:
        return True
    raw = (posted_at or "").strip()
    if not raw:
        return True

    ref = now or datetime.now(timezone.utc)
    cutoff = ref - timedelta(hours=max_age_hours)
    low = raw.lower()

    # Relative phrasing ("Posted Today", "3 hours ago", "Yesterday", "Posted 2 Days Ago", "30+ days ago")
    if any(tok in low for tok in ("today", "just now", "minute", "hour", "moments ago")):
        m_hr = re.search(r"(\d+)\s*\+?\s*hour", low)
        return True if not m_hr else int(m_hr.group(1)) <= max_age_hours
    if "yesterday" in low:
        return max_age_hours >= 24
    m_days = re.search(r"(\d+)\s*\+?\s*day", low)
    if m_days:
        return int(m_days.group(1)) * 24 <= max_age_hours
    if any(tok in low for tok in ("week", "month", "year")):
        return False

    # Unix epoch seconds/ms
    if re.fullmatch(r"\d{10,13}", raw):
        ts = int(raw[:10])
        return datetime.fromtimestamp(ts, tz=timezone.utc) >= cutoff

    # ISO 8601 with or without time
    iso_candidate = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
    try:
        dt = datetime.fromisoformat(iso_candidate)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        if "T" in raw or ":" in raw:
            return dt >= cutoff
        return dt.date() >= cutoff.date()
    except ValueError:
        pass

    # RFC 2822 (RSS pubDate)
    try:
        dt = parsedate_to_datetime(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt >= cutoff
    except Exception:
        pass

    # Human date formats like "Dec 20, 2026" or "December 20, 2026"
    for fmt in ("%b %d, %Y", "%B %d, %Y", "%d %b %Y", "%Y/%m/%d"):
        try:
            dt = datetime.strptime(raw, fmt).replace(tzinfo=timezone.utc)
            return dt.date() >= cutoff.date()
        except ValueError:
            continue

    return True


def fetch_all(
    sources_cfg: dict[str, Any],
    source_counts_out: dict[str, int] | None = None,
) -> tuple[list[JobRecord], list[str]]:
    """Run every configured fetcher concurrently where beneficial and collect jobs + errors."""
    max_age_hours = int(sources_cfg.get("max_age_hours", 0) or 0)
    adapters = [
        ("IBM Careers", lambda: fetch_ibm(sources_cfg.get("ibm", {}))),
        ("Amazon Jobs", lambda: fetch_amazon(sources_cfg.get("amazon", {}))),
        ("Google Careers", lambda: fetch_google(sources_cfg.get("google", {}))),
        ("LTIMindtree Careers", lambda: fetch_ltimindtree(sources_cfg.get("ltimindtree", {}))),
        ("Accenture Careers", lambda: fetch_accenture(sources_cfg.get("accenture", {}))),
        ("Deloitte Careers", lambda: fetch_deloitte(sources_cfg.get("deloitte", {}))),
        ("Capgemini Careers", lambda: fetch_capgemini(sources_cfg.get("capgemini", {}))),
        ("PwC Careers", lambda: fetch_pwc(sources_cfg.get("pwc", {}))),
        ("KPMG Careers", lambda: fetch_kpmg(sources_cfg.get("kpmg", {}))),
        ("Infosys Careers", lambda: fetch_infosys(sources_cfg.get("infosys", {}))),
        ("Apify Actors", lambda: fetch_apify(sources_cfg.get("apify", {}))),
        ("Greenhouse MNCs", lambda: fetch_greenhouse(sources_cfg.get("greenhouse_boards", []))),
        ("Remotive", lambda: fetch_remotive(sources_cfg.get("remotive", {}))),
        ("Arbeitnow", lambda: fetch_arbeitnow(sources_cfg.get("arbeitnow", {}))),
        ("Jobicy", lambda: fetch_jobicy(sources_cfg.get("jobicy", {}))),
        ("RemoteOK", lambda: fetch_remoteok(sources_cfg.get("remoteok", {}))),
    ]

    all_jobs: list[JobRecord] = []
    errors: list[str] = []
    counts: dict[str, int] = {}

    def _exec_adapter(item: tuple[str, Callable[[], list[JobRecord]]]) -> tuple[str, list[JobRecord], str | None]:
        name, fn = item
        try:
            fetched = fn()
            if max_age_hours > 0:
                fetched = [j for j in fetched if is_within_max_age(j.posted_at, max_age_hours)]
            LOGGER.info("Fetched %d jobs from %s", len(fetched), name)
            return name, fetched, None
        except Exception as exc:
            msg = f"{name}: {exc}"
            LOGGER.warning("Fetcher failed - %s", msg)
            return name, [], msg

    for name, fetched, err in _run_parallel(adapters, _exec_adapter, max_workers=6):
        if err:
            errors.append(err)
            if name != "Apify Actors":
                counts[name] = 0
            continue
        if name == "Apify Actors":
            if os.getenv("APIFY_TOKEN", "").strip():
                for actor_cfg in sources_cfg.get("apify", {}).get("actors", []):
                    if actor_cfg.get("enabled", True):
                        aname = (actor_cfg.get("name") or actor_cfg.get("actor") or "").strip()
                        if aname:
                            counts.setdefault(aname, 0)
            for job in fetched:
                counts[job.source] = counts.get(job.source, 0) + 1
        else:
            key = name.lower().split()[0]
            cfg_block = sources_cfg.get(key)
            is_enabled = True if name == "Greenhouse MNCs" else (cfg_block.get("enabled", True) if isinstance(cfg_block, dict) else True)
            if fetched or is_enabled:
                counts[name] = len(fetched)
        all_jobs.extend(fetched)

    if source_counts_out is not None:
        source_counts_out.clear()
        source_counts_out.update(counts)

    # Deduplicate within the same run by uid
    deduped: dict[str, JobRecord] = {}
    for job in all_jobs:
        if job.title and job.url:
            deduped.setdefault(job.uid, job)
    return list(deduped.values()), errors
