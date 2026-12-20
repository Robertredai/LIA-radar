"""Built-in public job-source pages; no paid search API is used here."""
from __future__ import annotations

import hashlib
import re
import time
from datetime import date

from app.collectors.keywords import (
    evaluate, get_custom_keywords, get_exclude_keywords, _has_positive_lia_signal,
    has_lia_title_signal,
)
from app.collectors.jobtech import security_role_text
from app.company_monitor import (
    _is_editorial_opportunity_url, _website_item_links, _website_page_targets,
)
from app.db import get_connection
from app.material_ingest import ExtractionError, fetch_public_page

# `mode` is either `crawl`, `jobtech` (official free API already in use), or
# `link_only` (kept visible but not fetched automatically).
DEFAULT_JOB_SOURCES = (
    ("Arbetsförmedlingen Platsbanken", "https://arbetsformedlingen.se/platsbanken", "jobtech"),
    ("LinkedIn Jobs", "https://www.linkedin.com/jobs/", "link_only"),
    ("Indeed Sverige", "https://se.indeed.com/", "crawl"),
    ("Jobbsafari", "https://jobbsafari.se/", "crawl"),
    ("Jobbland", "https://jobbland.se/", "crawl"),
    ("Jobb.nu", "https://jobb.nu/", "crawl"),
    ("Monster Sverige", "https://www.monster.se/", "crawl"),
    ("Glassdoor", "https://www.glassdoor.com/", "crawl"),
    ("Google – lediga jobb i Sverige", "https://www.google.com/search?q=lediga+jobb+i+Sverige", "crawl"),
    ("EURES", "https://eures.europa.eu/", "crawl"),
    ("Academic Work", "https://www.academicwork.se/", "crawl"),
    ("StudentConsulting", "https://www.studentconsulting.com/", "crawl"),
    ("Manpower", "https://www.manpower.se/", "crawl"),
    ("Experis", "https://www.experis.se/", "crawl"),
    ("Jefferson Wells", "https://www.jeffersonwells.se/", "crawl"),
    ("Randstad", "https://www.randstad.se/", "crawl"),
    ("Adecco Sverige", "https://www.adecco.com/sv-se", "crawl"),
    ("Poolia", "https://www.poolia.se/", "crawl"),
    ("Bravura", "https://www.bravura.se/", "crawl"),
    ("Wise", "https://www.wise.se/", "crawl"),
    ("TNG", "https://www.tng.se/", "crawl"),
    ("Lernia", "https://www.lernia.se/", "crawl"),
    ("OnePartnerGroup", "https://www.onepartnergroup.se/", "crawl"),
    ("Uniflex", "https://www.uniflex.se/", "crawl"),
    ("Perido", "https://perido.se/", "crawl"),
    ("Nexer Group", "https://www.nexergroup.com/", "crawl"),
    ("SJR", "https://www.sjr.se/", "crawl"),
    ("A-Hub", "https://www.a-hub.se/", "crawl"),
    ("ITjobb", "https://itjobb.se/", "crawl"),
    ("Nordjobb", "https://www.nordjobs.se/", "crawl"),
    ("Talangen", "https://talangen.com/", "crawl"),
    ("Wise IT – lediga jobb", "https://www.wise.se/specialistomraden/it/lediga-jobb/", "crawl"),
    ("Techjobs", "https://www.techjobs.se/", "crawl"),
    ("Jobbsprånget", "https://www.jobbspranget.se/", "crawl"),
    ("Graduateland", "https://graduateland.com/", "crawl"),
    ("Traineeguiden", "https://www.traineeguiden.se/", "crawl"),
    ("Karriärföretagen", "https://karriarforetagen.se/", "crawl"),
    ("Knowit – jobb", "https://www.knowit.se/jobb/", "crawl"),
    ("Offentliga Jobb", "https://www.offentligajobb.se/", "crawl"),
    ("Sveriges Kommuner och Regioner", "https://skr.se/", "crawl"),
    ("Regeringskansliet", "https://www.regeringen.se/jobba-hos-oss/", "crawl"),
    ("Polisen – jobb och utbildning", "https://polisen.se/jobb-och-utbildning/", "crawl"),
    ("Försvarsmakten", "https://www.forsvarsmakten.se/", "crawl"),
    ("FRA", "https://www.fra.se/", "crawl"),
    ("Säkerhetspolisen", "https://sakerhetspolisen.se/", "crawl"),
    ("MSB", "https://www.msb.se/", "crawl"),
    ("Försäkringskassan", "https://www.forsakringskassan.se/", "crawl"),
    ("Skatteverket", "https://www.skatteverket.se/", "crawl"),
    ("Trafikverket", "https://www.trafikverket.se/", "crawl"),
)

MAX_SOURCE_SCANS_PER_RUN = 100
MAX_INDEX_PAGES_PER_SOURCE = 2
MAX_DETAIL_PAGES_PER_SOURCE = 3
MAX_DETAIL_PAGES_PER_RUN = 70
SOURCE_FETCH_DELAY_SECONDS = 0.35
SOURCE_TEXT_LIMIT = 5000


def _source_key(name: str, url: str) -> str:
    return hashlib.sha256(f"{name}|{url}".encode("utf-8")).hexdigest()[:16]


def _candidate_hash(title: str, url: str) -> str:
    return hashlib.sha256(f"{title.strip().lower()}|{url.strip().lower()}".encode("utf-8")).hexdigest()


def _scan_due_today(key: str, today: str) -> bool:
    with get_connection() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return bool(row and row[0] == today)


def _mark_scanned(key: str, today: str) -> None:
    with get_connection() as conn:
        conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, today))
        conn.commit()


def _store_candidate(title: str, source_name: str, source_url: str, description: str,
                     score: int, area: str, opportunity_type: str) -> bool:
    title = " ".join((title or "").split())[:300]
    source_url = (source_url or "").strip()[:2048]
    description = " ".join((description or "").split())[:SOURCE_TEXT_LIMIT]
    if not title or not source_url or not score:
        return False
    content_hash = _candidate_hash(title, source_url)
    with get_connection() as conn:
        if conn.execute("SELECT 1 FROM opportunities WHERE content_hash=?", (content_hash,)).fetchone():
            return False
        cur = conn.execute(
            """INSERT OR IGNORE INTO job_source_candidates
               (title, company, source_name, source_url, description, location,
                category, opportunity_type, relevance_score, content_hash)
               VALUES (?, '', ?, ?, ?, '', ?, ?, ?, ?)""",
            (title, source_name[:160], source_url, description, area, opportunity_type, score, content_hash),
        )
        conn.commit()
        return cur.rowcount == 1


def _mark_curated_source(url: str, result: str) -> None:
    with get_connection() as conn:
        conn.execute(
            """UPDATE job_page_sources SET last_checked=datetime('now'), last_result=?,
               updated_at=datetime('now') WHERE url=?""",
            (result, url),
        )
        conn.commit()


def _auto_import_opportunity(title: str, source_name: str, source_url: str, description: str,
                             *, force_lia: bool = False) -> tuple[int, int, int]:
    """Insert a user-authorized source match directly into saved opportunities."""
    from app.collectors.runner import import_items

    title = " ".join((title or "").split())
    title = re.sub(r"\s+Facebook\s+LinkedIn\s+Twitter\s+YouTube$", "", title, flags=re.IGNORECASE)
    title = re.sub(r"\s*\|\s*Jobylon$", "", title, flags=re.IGNORECASE)
    company = source_name.split(" — ", 1)[0].strip()
    location = ""
    # Keep only a real location signal, never a platform suffix such as "| Jobylon".
    if company and re.search(rf"\|\s*{re.escape(company)}\b", title, re.IGNORECASE):
        location = re.split(rf"\|\s*{re.escape(company)}\b", title, maxsplit=1, flags=re.IGNORECASE)[-1].strip(" —,-")
    if not location:
        match = re.search(r"\b(?:Plats|Location)\s+(.{1,100}?)(?=\s+(?:Publicerad|Published|Sista|Deadline|Om|Ansök)\b|[.;\n]|$)", description, re.IGNORECASE)
        if match:
            location = match.group(1).strip(" ,—-")
            if re.match(r"(?:där\b|där du\b|where\b|in this role\b)", location, re.IGNORECASE):
                location = ""
    if not location and re.search(r"\bFlera platser\b", description, re.IGNORECASE):
        location = "Flera platser"
    if not location:
        match = re.search(r"[—–]\s*([^|·]{2,60}?)(?:\s*[·|]|$)", title)
        if match and not re.search(r"\b(?:lia|praktik|internship|security analyst)\b", match.group(1), re.IGNORECASE):
            location = match.group(1).strip(" ,-—")
    counts = import_items([{
        "title": title,
        "company": company,
        "url": source_url,
        "description": description,
        "match_description": description,
        "location": location,
        "force_lia": force_lia,
    }], f"Karriärsida: {source_name}")
    if counts[0] or counts[1]:
        with get_connection() as conn:
            conn.execute(
                "UPDATE job_source_candidates SET status='reviewed' WHERE source_url=? AND status='new'",
                (source_url,),
            )
            conn.commit()
    return counts


def scan_default_job_sources(cancel_event=None, *, sources=None,
                             skip_daily: bool = True, curated: bool = False) -> dict:
    """Scan public job-source pages and return unverified candidate counts.

    The crawler never submits forms or uses a paid search API. It fetches only
    public pages allowed by the existing URL/robots checks, then follows a
    bounded set of relevant job-detail links.
    """
    today = date.today().isoformat()
    configured_sources = tuple(DEFAULT_JOB_SOURCES if sources is None else sources)
    summary = {"sources_checked": 0, "sources_skipped": 0, "pages_checked": 0,
               "candidates_found": 0, "auto_imported": 0, "auto_import_duplicates": 0,
               "link_only_sources": 0, "configured_sources": len(configured_sources),
               "cancelled": False, "errors": []}
    excluded, custom = get_exclude_keywords(), get_custom_keywords()
    detail_budget = MAX_DETAIL_PAGES_PER_RUN

    def mark_source(key: str, url: str, result: str) -> None:
        if skip_daily:
            _mark_scanned(key, today)
        if curated:
            _mark_curated_source(url, result)

    for source_name, source_url, mode in configured_sources[:MAX_SOURCE_SCANS_PER_RUN]:
        is_direct_detail = mode.startswith("detail")
        auto_import = mode.endswith("_auto")
        if cancel_event and cancel_event.is_set():
            summary["cancelled"] = True
            break
        if mode == "link_only":
            summary["link_only_sources"] += 1
            continue
        # Platsbanken is already covered by the official, free JobTech API.
        if mode == "jobtech":
            continue
        key = f"job_source_last_scan:{_source_key(source_name, source_url)}"
        if skip_daily and _scan_due_today(key, today):
            continue
        summary["sources_checked"] += 1
        pages = []
        try:
            title, text, final_url, links = fetch_public_page(source_url, include_links=True)
            pages.append((final_url, title, text, links))
            summary["pages_checked"] += 1
            if cancel_event and cancel_event.is_set():
                summary["cancelled"] = True
                break
            if cancel_event:
                if cancel_event.wait(SOURCE_FETCH_DELAY_SECONDS):
                    summary["cancelled"] = True
                    break
            else:
                time.sleep(SOURCE_FETCH_DELAY_SECONDS)
        except ExtractionError:
            if cancel_event and cancel_event.is_set():
                summary["cancelled"] = True
                break
            summary["sources_skipped"] += 1
            mark_source(key, source_url, "skipped")
            continue
        except (OSError, ValueError) as exc:
            if cancel_event and cancel_event.is_set():
                summary["cancelled"] = True
                break
            summary["errors"].append(f"{source_name}: {exc.__class__.__name__}")
            mark_source(key, source_url, "error")
            continue

        if summary["cancelled"]:
            break
        if is_direct_detail:
            direct_url, direct_title, direct_text, _ = pages[0]
            if not has_lia_title_signal(direct_title):
                mark_source(key, source_url, "checked")
                continue
            score, area, opportunity_type = evaluate(
                direct_title, direct_text, exclude_kw=excluded, custom_keywords=custom,
                security_description=security_role_text(direct_text),
            )
            manual_lia_signal = auto_import and is_direct_detail and _has_positive_lia_signal(
                f"{direct_title} {direct_text}", custom.get("lia", []),
            )
            relevant_curated_lia = (
                score and opportunity_type == "LIA / Praktik"
            ) if curated else (
                score and opportunity_type in {"LIA / Praktik"}
            )
            if relevant_curated_lia or manual_lia_signal:
                if auto_import:
                    imported, duplicates, _ = _auto_import_opportunity(
                        direct_title, source_name, direct_url, direct_text,
                        force_lia=manual_lia_signal,
                    )
                    summary["auto_imported"] += imported
                    summary["auto_import_duplicates"] += duplicates
                elif _store_candidate(
                    direct_title, source_name, direct_url, direct_text,
                    score, area, opportunity_type,
                ):
                    summary["candidates_found"] += 1
            mark_source(key, source_url, "checked")
            continue
        targets = _website_page_targets(final_url, links, career_only=True)[:MAX_INDEX_PAGES_PER_SOURCE]
        for target in targets:
            if cancel_event and cancel_event.is_set():
                summary["cancelled"] = True
                break
            try:
                page_title, page_text, page_final_url, page_links = fetch_public_page(target, include_links=True)
                pages.append((page_final_url, page_title, page_text, page_links))
                summary["pages_checked"] += 1
                if cancel_event and cancel_event.wait(SOURCE_FETCH_DELAY_SECONDS):
                    summary["cancelled"] = True
                    break
                if not cancel_event:
                    time.sleep(SOURCE_FETCH_DELAY_SECONDS)
            except (ExtractionError, OSError, ValueError):
                if cancel_event and cancel_event.is_set():
                    summary["cancelled"] = True
                    break
                continue
        if summary["cancelled"]:
            break

        seen_targets = set()
        detail_links = []
        for page_url, _, _, page_links in pages:
            for target, link_title in _website_item_links(page_url, page_links, "opportunity"):
                if target not in seen_targets:
                    seen_targets.add(target)
                    detail_links.append((target, link_title))
        detail_links = detail_links[:MAX_DETAIL_PAGES_PER_SOURCE]
        for target, link_title in detail_links:
            if cancel_event and cancel_event.is_set():
                summary["cancelled"] = True
                break
            if _is_editorial_opportunity_url(target):
                continue
            if detail_budget <= 0:
                break
            detail_budget -= 1
            try:
                detail_title, detail_text, detail_url = fetch_public_page(target)
                summary["pages_checked"] += 1
                if cancel_event and cancel_event.wait(SOURCE_FETCH_DELAY_SECONDS):
                    summary["cancelled"] = True
                    break
                if not cancel_event:
                    time.sleep(SOURCE_FETCH_DELAY_SECONDS)
            except (ExtractionError, OSError, ValueError):
                if cancel_event and cancel_event.is_set():
                    summary["cancelled"] = True
                    break
                continue
            resolved_title = detail_title or link_title
            if not has_lia_title_signal(resolved_title):
                continue
            score, area, opportunity_type = evaluate(
                resolved_title, detail_text, exclude_kw=excluded,
                custom_keywords=custom, security_description=security_role_text(detail_text),
            )
            if not score:
                continue
            if curated and opportunity_type != "LIA / Praktik":
                continue
            if not curated and opportunity_type not in {"LIA / Praktik"}:
                continue
            if auto_import:
                imported, duplicates, _ = _auto_import_opportunity(
                    detail_title or link_title, source_name, detail_url, detail_text,
                )
                summary["auto_imported"] += imported
                summary["auto_import_duplicates"] += duplicates
            elif _store_candidate(detail_title or link_title, source_name, detail_url,
                                  detail_text, score, area, opportunity_type):
                summary["candidates_found"] += 1
        if summary["cancelled"]:
            break
        mark_source(key, source_url, "checked")
        if detail_budget <= 0:
            break

    return summary


def scan_curated_job_pages(cancel_event=None, *, source_ids: list[int] | None = None) -> dict:
    """Scan user-selected pages, optionally retrying only a chosen active source."""
    with get_connection() as conn:
        if source_ids is None:
            rows = conn.execute(
                "SELECT name,url,source_kind,auto_import FROM job_page_sources WHERE active=1 ORDER BY name COLLATE NOCASE LIMIT ?",
                (MAX_SOURCE_SCANS_PER_RUN,),
            ).fetchall()
        else:
            valid_ids = sorted({int(value) for value in source_ids if int(value) > 0})
            if not valid_ids:
                rows = []
            else:
                marks = ",".join("?" for _ in valid_ids)
                rows = conn.execute(
                    f"SELECT name,url,source_kind,auto_import FROM job_page_sources WHERE active=1 AND id IN ({marks}) ORDER BY name COLLATE NOCASE",
                    valid_ids,
                ).fetchall()
    sources = tuple((
        row["name"], row["url"],
        ("detail" if row["source_kind"] == "detail" else "crawl") + ("_auto" if row["auto_import"] else ""),
    ) for row in rows)
    return scan_default_job_sources(
        cancel_event, sources=sources, skip_daily=False, curated=True,
    )
