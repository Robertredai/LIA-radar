"""User-triggered and scheduled monitoring for public job and event signals.

The monitor reads targeted public job/event search feeds, bounded company
career/event pages, and (only when configured) the SerpApi Google Search API.
Relevant public job-detail links may lead to an external ATS; every fetch still
uses the public-URL and robots checks. Results remain unverified; LinkedIn pages
are not fetched. Editorial news/article monitoring is intentionally disabled.
"""
from __future__ import annotations

import calendar
import hashlib
import os
import re
import time
from datetime import date, datetime, timezone
from urllib.parse import quote_plus, unquote, urljoin, urlsplit

import feedparser
import requests

from app.collectors.http import fetch_text
from app.collectors.jobtech import security_role_text
from app.collectors.keywords import evaluate, get_custom_keywords, get_exclude_keywords, has_lia_title_signal
from app.db import get_connection
from app.material_ingest import ExtractionError, fetch_public_page

SERPAPI_URL = "https://serpapi.com/search.json"
SERPAPI_PROVIDER = "SerpApi Google Search"
SERPAPI_DEFAULT_MONTHLY_CAP = 200
SERPAPI_HARD_CAP = 10_000
SERPAPI_MAX_CALLS_PER_RUN = 20
MAX_COMPANIES_PER_RSS_RUN = 100
MAX_WEBSITE_COMPANIES_PER_RUN = 100
MAX_CONTENT_PAGES_PER_COMPANY = 4
MAX_WEBSITE_FETCHES_PER_COMPANY = 12
MAX_EVENT_ITEMS_PER_PAGE = 4
MAX_CAREER_DETAILS_PER_PAGE = 6
WEBSITE_REQUEST_DELAY_SECONDS = 0.6
LOOKBACK_MONTH_CHOICES = (1, 3, 6, 12, 24)
LOOKBACK_SETTING_KEY = "company_monitor_lookback_months"
DEFAULT_LOOKBACK_MONTHS = 6
SERPAPI_KEYRING_SERVICE = "LIA Radar"
SERPAPI_KEYRING_USERNAME = "serpapi_api_key"
RSS_USER_AGENT = "LIA-Radar/1.0 (local company monitoring)"

ROLE_QUERY = '"{company}" (LIA OR praktik OR internship) (cybersecurity OR "IT-säkerhet" OR SOC OR SIEM)'
EVENT_QUERY = '"{company}" (event OR webinar OR workshop OR meetup OR konferens OR karriärdag OR student) (cybersecurity OR security OR IT-säkerhet)'
LINKEDIN_QUERY = 'site:linkedin.com ("{company}") (LIA OR praktik OR internship OR webinar OR event)'

EVENT_WORDS = (
    "event", "webinar", "webbinar", "workshop", "meetup", "konferens", "karriärdag",
    "career fair", "career day", "studentmässa", "mässa", "seminarium",
    "open house", "öppet hus", "frukostseminarium", "lunchseminarium",
)
ROLE_WORDS = (
    "lia", "praktik", "internship", "intern",
    "penetration tester", "soc analyst", "security analyst", "säkerhetsanalytiker",
)
EDITORIAL_OPPORTUNITY_PATH_HINTS = (
    "/kunskap/", "/blog/", "/artikel/", "/articles/", "/stories/",
    "/nyheter/", "/news/", "/min-resa/", "/medarbetarberattelser/",
)


def _is_editorial_opportunity_url(url: str) -> bool:
    path = unquote(urlsplit(url).path).casefold()
    return any(hint in path for hint in EDITORIAL_OPPORTUNITY_PATH_HINTS)


def get_serpapi_key() -> str:
    """Read the key from Windows Credential Manager, then environment fallback."""
    try:
        import keyring
        value = keyring.get_password(SERPAPI_KEYRING_SERVICE, SERPAPI_KEYRING_USERNAME)
        if value:
            return value.strip()
    except Exception:
        pass
    return os.environ.get("LIA_RADAR_SERPAPI_KEY", "").strip()


def store_serpapi_key(value: str) -> bool:
    """Store a key in the OS keyring; never persist it in SQLite or source files."""
    try:
        import keyring
        keyring.set_password(SERPAPI_KEYRING_SERVICE, SERPAPI_KEYRING_USERNAME, value)
        return True
    except Exception:
        return False


def delete_serpapi_key() -> bool:
    try:
        import keyring
        keyring.delete_password(SERPAPI_KEYRING_SERVICE, SERPAPI_KEYRING_USERNAME)
        return True
    except Exception:
        return False


def _clean_result_url(value: str) -> str:
    value = (value or "").strip()
    try:
        parsed = urlsplit(value)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
            return ""
        if parsed.username or parsed.password:
            return ""
        return value[:2048]
    except ValueError:
        return ""


def _published(entry) -> str | None:
    parsed = entry.get("published_parsed") or entry.get("updated_parsed")
    if not parsed:
        return None
    try:
        return datetime(*parsed[:6], tzinfo=timezone.utc).isoformat()
    except (TypeError, ValueError):
        return None


def _months_before(reference: date, months: int) -> date:
    """Subtract calendar months, clamping dates such as March 31 to month end."""
    absolute_month = reference.year * 12 + (reference.month - 1) - months
    year, month_zero = divmod(absolute_month, 12)
    month = month_zero + 1
    day = min(reference.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def get_monitor_lookback_months() -> int:
    with get_connection() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key=?", (LOOKBACK_SETTING_KEY,)).fetchone()
    try:
        value = int(row[0]) if row else DEFAULT_LOOKBACK_MONTHS
    except (ValueError, TypeError):
        value = DEFAULT_LOOKBACK_MONTHS
    return value if value in LOOKBACK_MONTH_CHOICES else DEFAULT_LOOKBACK_MONTHS


def _published_within(published_at: str | None, cutoff: date) -> bool:
    """Apply a strict date bound where source results provide a parseable date.

    Some search providers return relative or missing dates. Their query is still
    constrained with Google's after: operator; those unparseable results are
    retained rather than silently discarded.
    """
    if not published_at:
        return True
    try:
        published_date = date.fromisoformat(str(published_at).strip()[:10])
    except ValueError:
        return True
    return published_date >= cutoff


def _classify(title: str, snippet: str) -> str | None:
    text = f"{title} {snippet}".casefold()
    if any(word in text for word in EVENT_WORDS):
        return "event"
    if any(word in text for word in ROLE_WORDS):
        return "opportunity"
    return None


def _save_result(company_id: int, title: str, snippet: str, url: str, published_at: str | None,
                 source_name: str, provider: str, forced_type: str | None = None) -> bool:
    title = " ".join((title or "").split())[:300]
    snippet = " ".join((snippet or "").split())[:900]
    url = _clean_result_url(url)
    update_type = forced_type or _classify(title, snippet)
    if update_type not in {"event", "opportunity"}:
        update_type = None
    if not title or not url or not update_type:
        return False
    digest = hashlib.sha256(
        f"{company_id}|{title.casefold()}|{url.casefold()}".encode("utf-8")
    ).hexdigest()
    with get_connection() as conn:
        cur = conn.execute(
            """INSERT OR IGNORE INTO company_updates
               (company_id, update_type, title, snippet, source_name, source_url,
                published_at, provider, content_hash)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (company_id, update_type, title, snippet, source_name[:160], url,
             published_at, provider[:80], digest),
        )
        conn.commit()
        return cur.rowcount == 1


def _rss_search_url(query: str) -> str:
    return (
        "https://news.google.com/rss/search?q=" + quote_plus(query)
        + "&hl=sv&gl=SE&ceid=SE:sv"
    )


def _read_search_feed_query(company_id: int, company_name: str, query: str, cutoff: date | None = None) -> tuple[int, int, int]:
    """Read a targeted job/event feed and return counts for retained signals."""
    url = _rss_search_url(query)
    try:
        parsed = feedparser.parse(fetch_text(url))
    except Exception as exc:
        with get_connection() as conn:
            conn.execute(
                "UPDATE company_monitoring SET last_error=?,updated_at=datetime('now') WHERE company_id=?",
                (f"Sökflöde: {exc.__class__.__name__}"[:240], company_id),
            )
            conn.commit()
        return 1, 0, 0
    entries = parsed.entries[:30]
    saved = eligible = 0
    for entry in entries:
        title = (entry.get("title") or "").strip()
        # News feeds commonly append the publisher after a final dash.
        source_name = "Google RSS · jobb/event"
        if " - " in title:
            title, _, publisher = title.rpartition(" - ")
            if publisher.strip():
                source_name = publisher.strip()[:160]
        snippet = entry.get("summary") or entry.get("description") or ""
        published_at = _published(entry)
        if cutoff and not _published_within(published_at, cutoff):
            continue
        eligible += 1
        if _save_result(company_id, title, snippet, entry.get("link", ""), published_at,
                        source_name, "Google RSS · jobb/event"): 
            saved += 1
    return 1, eligible, saved


def _monthly_cap() -> int:
    raw = os.environ.get("LIA_RADAR_SERPAPI_MONTHLY_LIMIT", str(SERPAPI_DEFAULT_MONTHLY_CAP))
    try:
        value = int(raw)
    except ValueError:
        value = SERPAPI_DEFAULT_MONTHLY_CAP
    return max(0, min(value, SERPAPI_HARD_CAP))


def _reserve_search_call() -> bool:
    month = date.today().strftime("%Y-%m")
    cap = _monthly_cap()
    if cap <= 0:
        return False
    with get_connection() as conn:
        row = conn.execute(
            "SELECT calls FROM monitor_api_usage WHERE month=? AND provider=?",
            (month, SERPAPI_PROVIDER),
        ).fetchone()
        calls = row[0] if row else 0
        if calls >= cap:
            return False
        conn.execute(
            "INSERT INTO monitor_api_usage (month, provider, calls) VALUES (?, ?, 1) "
            "ON CONFLICT(month, provider) DO UPDATE SET calls=calls+1, updated_at=datetime('now')",
            (month, SERPAPI_PROVIDER),
        )
        conn.commit()
    return True


def _search_serpapi(query: str) -> tuple[bool, list[dict]]:
    api_key = get_serpapi_key()
    if not api_key or not _reserve_search_call():
        return False, []
    try:
        response = requests.get(
            SERPAPI_URL,
            params={"engine": "google", "q": query, "api_key": api_key,
                   "gl": "se", "hl": "sv", "num": 10},
            headers={"Accept": "application/json", "User-Agent": RSS_USER_AGENT},
            timeout=(5, 20),
        )
        response.raise_for_status()
        payload = response.json()
    except (requests.RequestException, ValueError):
        # Never include the request URL in logs: the provider key is a query parameter.
        return True, []
    results = payload.get("organic_results") or []
    items = []
    for result in results[:10]:
        items.append({
            "title": result.get("title", ""),
            "snippet": result.get("snippet", ""),
            "url": result.get("link", ""),
            "published_at": result.get("date"),
        })
    return True, items


def _search_api_targets() -> list[dict]:
    with get_connection() as conn:
        return [dict(row) for row in conn.execute(
            """SELECT c.id, c.name, m.last_search_at
               FROM company_monitoring m JOIN companies c ON c.id=m.company_id
               WHERE m.active=1 ORDER BY COALESCE(m.last_search_at, '') ASC, c.name COLLATE NOCASE"""
        ).fetchall()]


def _update_search_timestamp(company_id: int) -> None:
    with get_connection() as conn:
        conn.execute("UPDATE company_monitoring SET last_search_at=datetime('now'), updated_at=datetime('now') WHERE company_id=?", (company_id,))
        conn.commit()



_SWEDISH_MONTHS = {
    "januari": 1, "februari": 2, "mars": 3, "april": 4, "maj": 5, "juni": 6,
    "juli": 7, "augusti": 8, "september": 9, "oktober": 10, "november": 11, "december": 12,
}
_CONTENT_HINTS = ("event", "webinar", "workshop", "seminar", "meetup", "konferens")
_CAREER_HINT_PATTERN = re.compile(
    r"\b(?:careers?|karriär|karriar|jobb|jobba|praktik|internships?|vacanc(?:y|ies)|open positions|student jobs|lediga tjänster)\b",
    re.IGNORECASE,
)
_CAREER_DETAIL_WORDS = (
    "lia", "praktik", "internship", "intern",
    "student", "cyber", "säkerhet", "security", "soc", "siem", "pentest",
)
_EVENT_ITEM_WORDS = ("event", "webinar", "workshop", "seminarium", "seminar", "meetup", "konferens", "mässa", "career day")
_GENERIC_LINK_LABELS = {"events & webinars", "events", "webinars", "read more", "läs mer", "more"}


def _website_page_kind(url: str, title: str) -> str | None:
    value = f"{url} {title}".casefold()
    if any(word in value for word in ("event", "webinar", "workshop", "seminarium")):
        return "event"
    if _CAREER_HINT_PATTERN.search(value):
        return "opportunity"
    return None


def _same_site_target(base_url: str, href: str) -> str:
    if not href or href.strip().lower().startswith(("mailto:", "tel:", "javascript:", "#")):
        return ""
    target = urljoin(base_url, href.strip())
    try:
        parsed, base = urlsplit(target), urlsplit(base_url)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
            return ""
        if parsed.hostname.casefold() != (base.hostname or "").casefold():
            return ""
        if parsed.username or parsed.password:
            return ""
        return parsed._replace(fragment="").geturl()[:2048]
    except ValueError:
        return ""


def _career_detail_target(base_url: str, href: str) -> str:
    """Accept a relevant external ATS link; fetch_public_page still enforces SSRF/robots checks."""
    same_site = _same_site_target(base_url, href)
    if same_site:
        return same_site
    if not href or href.strip().lower().startswith(("mailto:", "tel:", "javascript:", "#")):
        return ""
    target = _clean_result_url(urljoin(base_url, href.strip()))
    try:
        parsed = urlsplit(target)
        if not target or parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
            return ""
        if parsed.username or parsed.password:
            return ""
        return parsed._replace(fragment="").geturl()[:2048]
    except ValueError:
        return ""


def _website_page_targets(home_url: str, links: list[dict], *, career_only: bool = False) -> list[str]:
    career_targets, content_targets = [], []
    seen = {home_url}
    for link in links:
        href = link.get("href", "")
        text = link.get("text", "")
        candidate = _same_site_target(home_url, href)
        if not candidate and _CAREER_HINT_PATTERN.search(f"{href} {text}"):
            candidate = _career_detail_target(home_url, href)
        if not candidate or candidate in seen:
            continue
        parsed = urlsplit(candidate)
        # Job detail links (often ?id=123) are processed from the career index,
        # not mistaken for listing pages here.
        if re.search(r"(?:^|&)(?:id|job_id|positionid|vacancyid)=", parsed.query, re.I):
            continue
        hint_text = f"{candidate} {text}"
        if _CAREER_HINT_PATTERN.search(hint_text):
            career_targets.append(candidate)
            seen.add(candidate)
        elif any(hint in hint_text.casefold() for hint in _CONTENT_HINTS):
            content_targets.append(candidate)
            seen.add(candidate)

    parsed_home = urlsplit(home_url)
    origin = f"{parsed_home.scheme}://{parsed_home.netloc}"
    # These fallbacks help when navigation is client-rendered or link labels
    # are generic. All candidates remain same-origin and fetches are bounded.
    career_fallback_paths = (
        "/karriar/lediga-jobb/", "/karriar/", "/karriar/spontanansokan/",
        "/lediga-jobb/", "/careers/", "/jobs/", "/jobb/",
    )
    content_fallback_paths = ("/event/", "/events/", "/webinar/")
    fallback_paths = career_fallback_paths if career_only else career_fallback_paths + content_fallback_paths
    fallback_targets = [origin + path for path in fallback_paths]
    targets = career_targets + ([] if career_only else content_targets) + fallback_targets
    unique = []
    for candidate in targets:
        if candidate not in unique and candidate != home_url:
            unique.append(candidate)
    return unique[:MAX_CONTENT_PAGES_PER_COMPANY]


def _website_item_links(page_url: str, links: list[dict], kind: str) -> list[tuple[str, str]]:
    if kind not in {"event", "opportunity"}:
        return []
    candidates = []
    seen = set()
    for link in links:
        title = " ".join((link.get("text") or "").split())[:300]
        target = (
            _career_detail_target(page_url, link.get("href", ""))
            if kind == "opportunity" else _same_site_target(page_url, link.get("href", ""))
        )
        if not target or not title or title.casefold() in _GENERIC_LINK_LABELS or target.rstrip("/") == page_url.rstrip("/"):
            continue
        value = f"{target} {title}".casefold()
        if kind == "event":
            relevant = any(word in value for word in _EVENT_ITEM_WORDS) or "post_type=event" in value
            priority = 0
        elif kind == "opportunity":
            relevant = any(word in value for word in _CAREER_DETAIL_WORDS)
            title_value = title.casefold()
            if any(word in title_value for word in ("lia", "praktik", "internship", "intern")):
                priority = 0
            else:
                priority = 1
        if relevant and target not in seen:
            candidates.append((priority, target, title))
            seen.add(target)
    candidates.sort(key=lambda item: (item[0], item[1]))
    limit = MAX_CAREER_DETAILS_PER_PAGE if kind == "opportunity" else MAX_EVENT_ITEMS_PER_PAGE
    return [(target, title) for _, target, title in candidates[:limit]]


def _extract_swedish_date(text: str) -> str | None:
    month_pattern = "|".join(_SWEDISH_MONTHS)
    match = re.search(rf"\b(\d{{1,2}})\s+({month_pattern})\s+(\d{{4}})\b", (text or "").casefold())
    if not match:
        return None
    try:
        return date(int(match.group(3)), _SWEDISH_MONTHS[match.group(2)], int(match.group(1))).isoformat()
    except ValueError:
        return None


def _crawl_company_website(company: dict, cutoff: date, *, career_only: bool = False,
                           cancel_event=None) -> tuple[int, int, list[str]]:
    """Read bounded same-origin career and event pages with SSRF guards."""
    website = (company.get("website") or "").strip()
    if not website or (cancel_event and cancel_event.is_set()):
        return 0, 0, []
    pages_checked = new_updates = 0
    errors = []
    try:
        _, home_text, home_url, home_links = fetch_public_page(website, include_links=True)
        pages_checked += 1
    except (ExtractionError, requests.RequestException, ValueError):
        return 0, 0, [f"Kunde inte kontrollera webbplatsen för {company['name']} (säkerhets-/robotskontroll eller nätverksfel)."]

    # Homepage itself may expose an event listing. Process only links whose
    # label or URL clearly signals events; never follow off-site links.
    pages = [(home_url, "", home_text, home_links)]
    for target in _website_page_targets(home_url, home_links, career_only=career_only):
        if (cancel_event and cancel_event.is_set()) or pages_checked >= MAX_WEBSITE_FETCHES_PER_COMPANY:
            break
        try:
            title, text, final_url, links = fetch_public_page(target, include_links=True)
        except (ExtractionError, requests.RequestException, ValueError):
            continue
        pages_checked += 1
        pages.append((final_url, title, text, links))
        if cancel_event and cancel_event.wait(WEBSITE_REQUEST_DELAY_SECONDS):
            break
        if not cancel_event:
            time.sleep(WEBSITE_REQUEST_DELAY_SECONDS)

    keyword_settings = None
    for page_url, page_title, page_text, links in pages:
        if cancel_event and cancel_event.is_set():
            break
        page_kind = _website_page_kind(page_url, page_title)
        if career_only:
            kind = "opportunity" if (
                page_kind == "opportunity" or _website_item_links(page_url, links, "opportunity")
            ) else None
        else:
            kind = page_kind
            if kind is None and _website_item_links(page_url, links, "event"):
                kind = "event"
            if kind is None and _website_item_links(page_url, links, "opportunity"):
                kind = "opportunity"
        if kind is None:
            continue
        item_links = _website_item_links(page_url, links, kind)
        if kind == "opportunity" and not item_links:
            # A career index is not itself an opening; only retain extracted
            # detail pages that pass the LIA/practice security relevance filter.
            continue
        if item_links:
            for target, link_title in item_links:
                if cancel_event and cancel_event.is_set():
                    break
                if kind == "opportunity" and _is_editorial_opportunity_url(target):
                    continue
                if pages_checked >= MAX_WEBSITE_FETCHES_PER_COMPANY:
                    break
                try:
                    detail_title, detail_text, final_url = fetch_public_page(target)
                    pages_checked += 1
                    if cancel_event and cancel_event.wait(WEBSITE_REQUEST_DELAY_SECONDS):
                        break
                    if not cancel_event:
                        time.sleep(WEBSITE_REQUEST_DELAY_SECONDS)
                except (ExtractionError, requests.RequestException, ValueError):
                    detail_title, detail_text, final_url = link_title, page_text, target
                if cancel_event and cancel_event.is_set():
                    break
                title = detail_title if detail_title and detail_title != final_url else link_title
                if kind == "opportunity":
                    # Company pages can contain internship links in navigation;
                    # only actual LIA/practice/internship headlines enter this lane.
                    if not has_lia_title_signal(title):
                        continue
                    if keyword_settings is None:
                        keyword_settings = (get_exclude_keywords(), get_custom_keywords())
                    exclude_keywords, custom_keywords = keyword_settings
                    score, _, opportunity_type = evaluate(
                        title, detail_text, exclude_kw=exclude_keywords,
                        custom_keywords=custom_keywords, security_description=security_role_text(detail_text),
                    )
                    if not score or opportunity_type not in {"LIA / Praktik"}:
                        continue
                    # Keep the full opening excerpt available for user review;
                    # deadlines and locations remain in the source text.
                    if _save_result(company["id"], title, detail_text, final_url, None,
                                    f"{company['name']} karriärsida", "Company website",
                                    forced_type="opportunity"):
                        new_updates += 1
                    continue

                published = _extract_swedish_date(detail_text)
                if published and not _published_within(published, cutoff):
                    continue
                if _save_result(company["id"], title, detail_text, final_url, published,
                                f"{company['name']} webbplats", "Company website", forced_type=kind):
                    new_updates += 1
        else:
            published = _extract_swedish_date(page_text)
            if not published or _published_within(published, cutoff):
                title = page_title or f"{company['name']} · Events & Webinars"
                if _save_result(company["id"], title, page_text, page_url, published,
                                f"{company['name']} webbplats", "Company website", forced_type=kind):
                    new_updates += 1
    return pages_checked, new_updates, errors

def run_company_monitor(max_companies: int | None = None, lookback_months: int | None = None,
                        *, include_search_api: bool = True, include_search_feeds: bool = True,
                        career_only: bool = False, cancel_event=None,
                        company_ids: list[int] | None = None) -> dict:
    """Check watched companies via job/event RSS, bounded career/event pages, and optional SERP API.

    All results are stored as unverified updates. Career crawling needs no search API.
    Targeted feeds cover roles and events only; editorial news/article monitoring is disabled.
    RSS and SerpApi can be independently disabled for standard-search/startup runs.
    """
    if lookback_months not in LOOKBACK_MONTH_CHOICES:
        lookback_months = get_monitor_lookback_months()
    cutoff = _months_before(date.today(), lookback_months)
    after_operator = f"after:{cutoff.isoformat()}"
    selected_company_ids = None
    if company_ids is not None:
        try:
            selected_company_ids = sorted({int(value) for value in company_ids if int(value) > 0})
        except (TypeError, ValueError):
            selected_company_ids = []
    summary = {"companies_checked": 0, "feeds_checked": 0, "results_found": 0,
               "new_updates": 0, "search_api_calls": 0, "lookback_months": lookback_months,
               "cutoff_date": cutoff.isoformat(), "cancelled": False, "website_companies_checked": 0,
               "website_pages_checked": 0, "errors": []}
    started = time.time()
    with get_connection() as conn:
        run_id = conn.execute("INSERT INTO company_monitor_runs DEFAULT VALUES").lastrowid
        if selected_company_ids is None:
            companies_sql = """SELECT c.id, c.name, c.website FROM company_monitoring m JOIN companies c ON c.id=m.company_id
                               WHERE m.active=1 ORDER BY COALESCE(m.last_checked, '') ASC, c.name COLLATE NOCASE LIMIT ?"""
            companies_params = (max(1, min(max_companies, MAX_COMPANIES_PER_RSS_RUN)) if max_companies else MAX_COMPANIES_PER_RSS_RUN,)
            website_filter = ""
            website_params = (MAX_WEBSITE_COMPANIES_PER_RUN,)
        elif selected_company_ids:
            selected_marks = ",".join("?" for _ in selected_company_ids)
            companies_sql = f"""SELECT c.id, c.name, c.website FROM companies c
                                WHERE c.id IN ({selected_marks}) ORDER BY c.name COLLATE NOCASE LIMIT ?"""
            limit = min(len(selected_company_ids), max_companies) if max_companies else len(selected_company_ids)
            companies_params = (*selected_company_ids, max(1, limit))
            website_filter = f" AND c.id IN ({selected_marks})"
            website_params = (*selected_company_ids, len(selected_company_ids))
        else:
            companies_sql = "SELECT c.id, c.name, c.website FROM companies c WHERE 0"
            companies_params = ()
            website_filter = " AND 0"
            website_params = (MAX_WEBSITE_COMPANIES_PER_RUN,)
        companies = [dict(row) for row in conn.execute(companies_sql, companies_params).fetchall()]
        if not include_search_feeds:
            companies = []
        website_sql = f"""SELECT c.id, c.name, c.website,
                      COALESCE((SELECT s.value FROM settings s
                                WHERE s.key='company_website_last_checked:' || c.id), '') AS site_last_checked
               FROM companies c
               WHERE COALESCE(c.website, '') != ''{website_filter}
               ORDER BY site_last_checked, c.name COLLATE NOCASE LIMIT ?"""
        website_companies = [dict(row) for row in conn.execute(website_sql, website_params).fetchall()]
        refresh_ids = {row["id"] for row in companies + website_companies}
        for refresh_id in refresh_ids:
            conn.execute(
                "UPDATE company_monitoring SET last_error=NULL,updated_at=datetime('now') WHERE company_id=?",
                (refresh_id,),
            )
        conn.commit()

    for company in companies:
        if cancel_event and cancel_event.is_set():
            summary["cancelled"] = True
            break
        company_id = company["id"]
        name = company["name"]
        queries = [
            ROLE_QUERY.format(company=name),
            EVENT_QUERY.format(company=name),
        ]
        for query in queries:
            if cancel_event and cancel_event.is_set():
                summary["cancelled"] = True
                break
            query = f"{query} {after_operator}"
            feed_count, found_count, new_count = _read_search_feed_query(company_id, name, query, cutoff)
            summary["feeds_checked"] += feed_count
            summary["results_found"] += found_count
            summary["new_updates"] += new_count
            if cancel_event:
                if cancel_event.wait(0.25):
                    summary["cancelled"] = True
                    break
            else:
                time.sleep(0.25)
        if summary["cancelled"]:
            break
        with get_connection() as conn:
            conn.execute("UPDATE company_monitoring SET last_checked=datetime('now'), updated_at=datetime('now') WHERE company_id=?", (company_id,))
            conn.commit()
        summary["companies_checked"] += 1

    for company in website_companies:
        if cancel_event and cancel_event.is_set():
            summary["cancelled"] = True
            break
        pages_checked, website_updates, website_errors = _crawl_company_website(
            company, cutoff, career_only=career_only, cancel_event=cancel_event
        )
        if cancel_event and cancel_event.is_set():
            summary["cancelled"] = True
            break
        summary["website_companies_checked"] += 1
        summary["website_pages_checked"] += pages_checked
        summary["new_updates"] += website_updates
        summary["errors"].extend(website_errors[:1])
        with get_connection() as conn:
            if website_errors:
                previous = conn.execute(
                    "SELECT last_error FROM company_monitoring WHERE company_id=?",
                    (company["id"],),
                ).fetchone()
                combined_error = "; ".join(filter(None, [previous[0] if previous else "", website_errors[0]]))[:300]
                conn.execute(
                    "UPDATE company_monitoring SET last_error=?,updated_at=datetime('now') WHERE company_id=?",
                    (combined_error, company["id"]),
                )
            conn.execute(
                "UPDATE company_monitoring SET last_checked=datetime('now'),updated_at=datetime('now') WHERE company_id=?",
                (company["id"],),
            )
            conn.execute(
                "INSERT OR REPLACE INTO settings (key, value) VALUES (?, datetime('now'))",
                (f"company_website_last_checked:{company['id']}",),
            )
            conn.commit()

    api_key_present = include_search_api and bool(get_serpapi_key()) and not (cancel_event and cancel_event.is_set())
    if api_key_present:
        api_targets = _search_api_targets()
        call_limit = min(SERPAPI_MAX_CALLS_PER_RUN, len(api_targets) * 2)
        selected = api_targets[: (call_limit + 1) // 2]
        for company in selected:
            for query in (f"{ROLE_QUERY.format(company=company['name'])} {after_operator}",
                          f"{LINKEDIN_QUERY.format(company=company['name'])} {after_operator}"): 
                if summary["search_api_calls"] >= SERPAPI_MAX_CALLS_PER_RUN:
                    break
                # No API call is attempted if the configured local allowance is exhausted.
                called, items = _search_serpapi(query)
                if not called:
                    break
                # Calls count even on provider errors, as a conservative local budget guard.
                summary["search_api_calls"] += 1
                summary["results_found"] += len(items)
                for result in items:
                    if not _published_within(result.get("published_at"), cutoff):
                        continue
                    if _save_result(company["id"], result.get("title", ""), result.get("snippet", ""),
                                    result.get("url", ""), result.get("published_at"),
                                    "Google Search result", SERPAPI_PROVIDER):
                        summary["new_updates"] += 1
                _update_search_timestamp(company["id"])
        if _monthly_cap() > 0 and not summary["search_api_calls"]:
            summary["errors"].append("Sökleverantörens månadsgräns är nådd eller ingen sökning kunde reserveras.")

    elapsed = time.time() - started
    with get_connection() as conn:
        conn.execute(
            """UPDATE company_monitor_runs SET finished_at=datetime('now'), companies_checked=?,
               feeds_checked=?, results_found=?, new_updates=?, search_api_calls=?, error=? WHERE id=?""",
            (summary["companies_checked"], summary["feeds_checked"], summary["results_found"],
             summary["new_updates"], summary["search_api_calls"],
             "; ".join(summary["errors"])[:500] or None, run_id),
        )
        conn.commit()
    summary["duration_seconds"] = round(elapsed, 1)
    return summary


def notify_local_alerts(limit: int = 5) -> int:
    """Show optional Windows toasts once; alerts remain visible in the local app."""
    try:
        from winotify import Notification
    except ImportError:
        return 0
    with get_connection() as conn:
        updates = conn.execute(
            """SELECT u.id, u.title, c.name AS company_name, u.update_type
               FROM company_updates u JOIN companies c ON c.id=u.company_id
               WHERE u.status='new' AND u.notified_at IS NULL
               ORDER BY u.discovered_at DESC LIMIT ?""", (limit,)
        ).fetchall()
        reminders = conn.execute(
            """SELECT r.id, r.title, r.due_date, c.name AS company_name
               FROM company_reminders r JOIN companies c ON c.id=r.company_id
               WHERE r.status='pending' AND r.notified_at IS NULL AND r.due_date <= date('now')
               ORDER BY r.due_date, r.id LIMIT ?""", (limit,)
        ).fetchall()
    shown = 0
    for row in updates:
        try:
            Notification(app_id="LIA Radar", title=f"Nytt hos {row['company_name']}",
                         msg=str(row["title"])[:180], duration="short").show()
            with get_connection() as conn:
                conn.execute("UPDATE company_updates SET notified_at=datetime('now') WHERE id=?", (row["id"],))
                conn.commit()
            shown += 1
        except Exception:
            continue
    for row in reminders:
        try:
            Notification(app_id="LIA Radar", title=f"Påminnelse: {row['company_name']}",
                         msg=str(row["title"])[:180], duration="short").show()
            with get_connection() as conn:
                conn.execute("UPDATE company_reminders SET notified_at=datetime('now') WHERE id=?", (row["id"],))
                conn.commit()
            shown += 1
        except Exception:
            continue
    return shown


def notify_new_updates(limit: int = 5) -> int:
    """Backward-compatible alias for the scheduled notification helper."""
    return notify_local_alerts(limit)
