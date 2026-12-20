"""Kör insamlingen: riktat filter, import, dubblettkontroll och körlogg."""
import json
import threading
import time
from datetime import date, datetime

from app.collectors import jobtech, rss
from app.collectors.keywords import (
    evaluate, get_custom_keywords, get_exclude_keywords, _has_positive_lia_signal,
    has_lia_title_signal,
)
from app.db import get_connection
from app.opportunity_utils import canonicalize_url, content_hash


def _content_hash(title: str, company: str, url: str) -> str:
    return content_hash(title, company, url)


def _setting(key: str, default: str = "1") -> str:
    with get_connection() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row[0] if row else default


def _log_run(source: str, found: int = 0, imported: int = 0, skipped: int = 0, error: str | None = None) -> None:
    with get_connection() as conn:
        conn.execute(
            "INSERT INTO runs (source, found, imported, skipped, error, finished_at) "
            "VALUES (?, ?, ?, ?, ?, datetime('now'))",
            (source, found, imported, skipped, error),
        )
        conn.commit()


def import_items(items: list[dict], source: str) -> tuple[int, int, int]:
    """Returnera antal (nya, dubbletter, ej relevanta)."""
    imported = duplicates = irrelevant = 0
    exclude_kw = get_exclude_keywords()
    custom_keywords = get_custom_keywords()
    with get_connection() as conn:
        for item in items:
            title = (item.get("title") or "").strip()
            if not title:
                irrelevant += 1
                continue
            # RSS queries can return ordinary job articles when unrelated
            # surrounding text mentions internships. Require the headline
            # itself to identify a placement before importing a feed result.
            if source.startswith("RSS:") and not has_lia_title_signal(title):
                irrelevant += 1
                continue
            match_description = item.get("match_description", item.get("description", ""))
            score, area, opportunity_type = evaluate(
                title, match_description,
                exclude_kw=exclude_kw, custom_keywords=custom_keywords,
                security_description=item.get("security_description"),
            )
            if not score and item.get("force_lia") and _has_positive_lia_signal(
                f"{title} {match_description}", custom_keywords.get("lia", []),
            ):
                # Explicitly user-selected LIA pages may be general IT rather
                # than a narrow security role; preserve the LIA result in the
                # user's manual list, while keeping ordinary crawls strict.
                score, area, opportunity_type = 70, "Övrig IT-säkerhet", "LIA / Praktik"
            if not score:
                irrelevant += 1
                continue
            company = (item.get("company") or "").strip()
            url = (item.get("url") or "").strip()
            normalized_url = canonicalize_url(url)
            item_hash = _content_hash(title, company, url)
            if normalized_url:
                duplicate = conn.execute(
                    "SELECT 1 FROM opportunities WHERE content_hash=? OR normalized_url=? OR url=? LIMIT 1",
                    (item_hash, normalized_url, url),
                ).fetchone()
            else:
                duplicate = conn.execute(
                    "SELECT 1 FROM opportunities WHERE content_hash=? LIMIT 1",
                    (item_hash,),
                ).fetchone()
            if duplicate:
                duplicates += 1
                continue
            conn.execute(
                """INSERT INTO opportunities
                   (title, company, url, normalized_url, source, description, location, category,
                    opportunity_type, relevance_score, content_hash, published_at, deadline_date)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                # Full ad copy is not stored; source dates are retained when available.
                (title, company, url, normalized_url, source, "",
                 item.get("location", ""), area, opportunity_type, score, item_hash,
                 (item.get("publication_date") or item.get("published_at") or "")[:32],
                 (item.get("application_deadline") or item.get("deadline_date") or "")[:10]),
            )
            imported += 1
        conn.commit()
    return imported, duplicates, irrelevant



def run_all(cancel_event: threading.Event | None = None) -> dict:
    """Kör aktiva RSS-/JobTech-källor och avbryt mellan nätverksanrop vid behov."""
    summary = {"found": 0, "imported": 0, "duplicates": 0, "irrelevant": 0, "skipped": 0, "errors": []}
    if _setting("collector_rss") == "1":
        with get_connection() as conn:
            feeds = conn.execute("SELECT name, url FROM feeds WHERE active = 1 ORDER BY id").fetchall()
        for feed in feeds:
            if cancel_event and cancel_event.is_set():
                summary["cancelled"] = True
                return summary
            name = f"RSS: {feed['name']}"
            try:
                items = rss.collect_feed(feed["url"], feed["name"])
                imp, dup, irrelevant = import_items(items, name)
                skip = dup + irrelevant
                _log_run(name, len(items), imp, skip)
                summary["found"] += len(items)
                summary["imported"] += imp
                summary["duplicates"] += dup
                summary["irrelevant"] += irrelevant
                summary["skipped"] += skip
            except Exception as exc:
                _log_run(name, error=str(exc)[:300])
                summary["errors"].append(f"{feed['name']}: {exc}")
            if cancel_event:
                if cancel_event.wait(1.5):
                    summary["cancelled"] = True
                    return summary
            else:
                time.sleep(1.5)

    if cancel_event and cancel_event.is_set():
        summary["cancelled"] = True
        return summary
    if _setting("collector_jobtech") == "1":
        name = "JobTech API (Arbetsförmedlingen)"
        try:
            items, query_errors = jobtech.collect_with_errors()
            if cancel_event and cancel_event.is_set():
                summary["cancelled"] = True
                return summary
            if not items and query_errors:
                raise RuntimeError(f"Alla JobTech-frågor misslyckades ({len(query_errors)} st).")
            imp, dup, irrelevant = import_items(items, name)
            skip = dup + irrelevant
            query_error_note = f"{len(query_errors)} sökfrågor misslyckades" if query_errors else None
            _log_run(name, len(items), imp, skip, error=query_error_note)
            if query_errors:
                summary["errors"].append(f"JobTech: {query_error_note}.")
            summary["found"] += len(items)
            summary["imported"] += imp
            summary["duplicates"] += dup
            summary["irrelevant"] += irrelevant
            summary["skipped"] += skip
        except Exception as exc:
            _log_run(name, error=str(exc)[:300])
            summary["errors"].append(f"JobTech API: {exc}")
    return summary


def retry_rss_feed(feed_id: int) -> dict:
    """Manually retry a single active RSS feed without rerunning every source."""
    with get_connection() as conn:
        feed = conn.execute("SELECT id,name,url FROM feeds WHERE id=? AND active=1", (feed_id,)).fetchone()
    if not feed:
        return {"error": "Flödet finns inte eller är inaktivt."}
    source_name = f"RSS: {feed['name']}"
    try:
        items = rss.collect_feed(feed["url"], feed["name"])
        imported, duplicates, irrelevant = import_items(items, source_name)
        skipped = duplicates + irrelevant
        _log_run(source_name, len(items), imported, skipped)
        return {"found": len(items), "imported": imported, "duplicates": duplicates, "error": ""}
    except Exception as exc:
        _log_run(source_name, error=str(exc)[:300])
        return {"error": f"{exc.__class__.__name__}: {str(exc)[:220]}"}


def retry_jobtech_source() -> dict:
    """Manually retry the JobTech API even if a previous run partially failed."""
    source_name = "JobTech API (Arbetsförmedlingen)"
    try:
        items, query_errors = jobtech.collect_with_errors()
        imported, duplicates, irrelevant = import_items(items, source_name)
        error = f"{len(query_errors)} sökfrågor misslyckades" if query_errors else None
        _log_run(source_name, len(items), imported, duplicates + irrelevant, error=error)
        return {"found": len(items), "imported": imported, "duplicates": duplicates, "error": error or ""}
    except Exception as exc:
        _log_run(source_name, error=str(exc)[:300])
        return {"error": f"{exc.__class__.__name__}: {str(exc)[:220]}"}


_COLLECTION_LOCK = threading.Lock()
_RUN_STATE_LOCK = threading.RLock()
_CURRENT_CANCEL_EVENT: threading.Event | None = None
_PENDING_SEARCH_OPTIONS: dict | None = None
STARTUP_SEARCH_DATE_KEY = "startup_search_last_date_v2"


class _CollectionCancelled(Exception):
    pass


def _raise_if_cancelled(cancel_event: threading.Event) -> None:
    if cancel_event.is_set():
        raise _CollectionCancelled()


def _set_collection_message(message: str) -> None:
    with get_connection() as conn:
        conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('collector_message', ?)",
                     (message[:500],))
        conn.commit()


def get_collection_status() -> dict:
    keys = ("collector_status", "collector_message", "collector_started_at", "collector_finished_at",
            "collector_core_finished_at", "collector_summary")
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT key, value FROM settings WHERE key IN (?, ?, ?, ?, ?, ?)", keys
        ).fetchall()
    values = {row["key"]: row["value"] for row in rows}
    try:
        summary = json.loads(values.get("collector_summary", "{}"))
    except (ValueError, TypeError):
        summary = {}
    return {
        "status": values.get("collector_status", "idle"),
        "message": values.get("collector_message", ""),
        "started_at": values.get("collector_started_at", ""),
        "finished_at": values.get("collector_finished_at", ""),
        "core_finished_at": values.get("collector_core_finished_at", ""),
        "summary": summary,
    }


def _set_collection_status(status: str, message: str, *, started_at: str | None = None,
                           finished_at: str | None = None, core_finished_at: str | None = None,
                           summary: dict | None = None) -> None:
    values = {
        "collector_status": status,
        "collector_message": message[:500],
        "collector_started_at": started_at or "",
        "collector_finished_at": finished_at or "",
        "collector_core_finished_at": core_finished_at or "",
        "collector_summary": json.dumps(summary or {}, ensure_ascii=False),
    }
    with get_connection() as conn:
        conn.executemany(
            "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
            list(values.items()),
        )
        conn.commit()


def _start_collection(*, include_company_monitor: bool = False, include_curated_sources: bool,
                      include_search_api: bool = False, replace_running: bool) -> str:
    """Start a collection, optionally queueing a replacement for a running one."""
    global _CURRENT_CANCEL_EVENT, _PENDING_SEARCH_OPTIONS
    options = {
        "include_company_monitor": include_company_monitor,
        "include_curated_sources": include_curated_sources,
        "include_search_api": include_search_api,
    }
    with _RUN_STATE_LOCK:
        if not _COLLECTION_LOCK.acquire(blocking=False):
            if replace_running and _CURRENT_CANCEL_EVENT is not None:
                _PENDING_SEARCH_OPTIONS = options
                _CURRENT_CANCEL_EVENT.set()
                _set_collection_message("Avbryter den pågående sökningen och startar den nya direkt efteråt…")
                return "restarting"
            return "running"

        cancel_event = threading.Event()
        _CURRENT_CANCEL_EVENT = cancel_event
        _PENDING_SEARCH_OPTIONS = None
        started = datetime.now().isoformat(timespec="seconds")
        try:
            _set_collection_status("running", "Söker efter LIA och praktik…", started_at=started)
        except Exception:
            _CURRENT_CANCEL_EVENT = None
            _COLLECTION_LOCK.release()
            raise

        def worker():
            global _CURRENT_CANCEL_EVENT, _PENDING_SEARCH_OPTIONS
            core_finished = ""
            summary = {"found": 0, "imported": 0, "duplicates": 0,
                       "irrelevant": 0, "skipped": 0, "errors": []}
            try:
                summary = run_all(cancel_event=cancel_event)
                _raise_if_cancelled(cancel_event)
                core_finished = datetime.now().isoformat(timespec="seconds")
                _set_collection_status(
                    "running",
                    f"Grundsökning klar: {summary['imported']} nya möjligheter. Valda jobb-/LIA-sidor och bevakade företag kontrolleras vidare…",
                    started_at=started, core_finished_at=core_finished, summary=summary,
                )
                if include_curated_sources:
                    from app.collectors.job_sources import scan_curated_job_pages
                    curated_summary = scan_curated_job_pages(cancel_event=cancel_event)
                    _raise_if_cancelled(cancel_event)
                    summary["curated_job_pages"] = curated_summary
                    summary["errors"].extend(curated_summary.get("errors", []))
                if include_company_monitor:
                    from app.company_monitor import get_monitor_lookback_months, run_company_monitor
                    site_summary = run_company_monitor(
                        max_companies=15,
                        lookback_months=get_monitor_lookback_months(),
                        include_search_api=include_search_api,
                        # Include free targeted RSS searches for watched companies;
                        # the paid SerpApi path remains explicitly opt-in.
                        include_search_feeds=True,
                        career_only=False,
                        cancel_event=cancel_event,
                    )
                    _raise_if_cancelled(cancel_event)
                    summary["company_scan"] = site_summary
                    summary["errors"].extend(site_summary.get("errors", []))
                finished = datetime.now().isoformat(timespec="seconds")
                message = (
                    f"Sökning klar: {summary['imported']} nya, {summary['duplicates']} dubbletter, "
                    f"{summary['irrelevant']} ej relevanta."
                )
                if summary.get("curated_job_pages"):
                    source_summary = summary["curated_job_pages"]
                    message += (
                        f" Valda jobbsidor: {source_summary['sources_checked']} kontrollerade, "
                        f"{source_summary.get('auto_imported', 0)} sparade direkt, "
                        f"{source_summary['candidates_found']} att granska."
                    )
                if summary.get("company_scan"):
                    site_summary = summary["company_scan"]
                    message += (
                        f" Företagssidor: {site_summary['website_companies_checked']} kontrollerade, "
                        f"{site_summary['new_updates']} obekräftade webbträffar."
                    )
                if summary["errors"]:
                    message += " Vissa källor gav fel."
                    status = "error"
                else:
                    status = "complete"
                _set_collection_status(
                    status, message, started_at=started, finished_at=finished,
                    core_finished_at=core_finished, summary=summary,
                )
            except _CollectionCancelled:
                finished = datetime.now().isoformat(timespec="seconds")
                with _RUN_STATE_LOCK:
                    replacement_waiting = _PENDING_SEARCH_OPTIONS is not None
                message = ("Byter till den nya sökningen…" if replacement_waiting
                           else "Sökningen avbröts. Redan hämtade resultat behålls.")
                _set_collection_status(
                    "running" if replacement_waiting else "cancelled", message,
                    started_at=started, finished_at=finished,
                    core_finished_at=core_finished, summary=summary,
                )
            except Exception as exc:
                finished = datetime.now().isoformat(timespec="seconds")
                _set_collection_status("error", f"Sökningen misslyckades: {exc.__class__.__name__}.",
                                       started_at=started, finished_at=finished,
                                       core_finished_at=core_finished, summary=summary)
            finally:
                with _RUN_STATE_LOCK:
                    pending = _PENDING_SEARCH_OPTIONS
                    _PENDING_SEARCH_OPTIONS = None
                    if _CURRENT_CANCEL_EVENT is cancel_event:
                        _CURRENT_CANCEL_EVENT = None
                    _COLLECTION_LOCK.release()
                if pending:
                    _start_collection(**pending, replace_running=False)

        try:
            threading.Thread(target=worker, name="lia-radar-collector", daemon=True).start()
        except Exception:
            _CURRENT_CANCEL_EVENT = None
            _COLLECTION_LOCK.release()
            raise
        return "started"


def start_background_collection(*, include_company_monitor: bool = False,
                                include_curated_sources: bool = True,
                                include_search_api: bool = False) -> bool:
    """Start the fast core search and selected pages; returns False if already active."""
    return _start_collection(
        include_company_monitor=include_company_monitor,
        include_curated_sources=include_curated_sources,
        include_search_api=include_search_api,
        replace_running=False,
    ) == "started"


def restart_background_collection(*, include_company_monitor: bool = False,
                                   include_curated_sources: bool = True,
                                   include_search_api: bool = False) -> str:
    """Cancel an in-flight search and queue one fresh run immediately after it stops."""
    return _start_collection(
        include_company_monitor=include_company_monitor,
        include_curated_sources=include_curated_sources,
        include_search_api=include_search_api,
        replace_running=True,
    )


def cancel_background_collection() -> bool:
    """Request cancellation between public page/network operations."""
    global _PENDING_SEARCH_OPTIONS
    with _RUN_STATE_LOCK:
        if _CURRENT_CANCEL_EVENT is None or not _COLLECTION_LOCK.locked():
            return False
        _PENDING_SEARCH_OPTIONS = None
        _CURRENT_CANCEL_EVENT.set()
        _set_collection_message("Avbryter sökningen… redan hämtade resultat behålls.")
        return True


def start_daily_startup_search() -> bool:
    """At app launch, start one free normal + career-site search per local day.

    Versioned key triggers one fresh startup search after the improved matching
    logic is installed, even if the previous app version already searched today.
    """
    today = date.today().isoformat()
    with get_connection() as conn:
        row = conn.execute(
            "SELECT value FROM settings WHERE key=?", (STARTUP_SEARCH_DATE_KEY,)
        ).fetchone()
    if row and row[0] == today:
        return False
    if not start_background_collection(include_company_monitor=True, include_curated_sources=True, include_search_api=False):
        return False
    with get_connection() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
            (STARTUP_SEARCH_DATE_KEY, today),
        )
        conn.commit()
    return True


def start_first_run_search() -> bool:
    """Backward-compatible name for the daily startup search."""
    return start_daily_startup_search()
