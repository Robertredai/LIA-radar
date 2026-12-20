"""Routes (webbadresser) för LIA Radar."""
import csv
import hashlib
import json
from io import BytesIO, StringIO
import os
import re
import sqlite3
from datetime import date, datetime
from urllib.parse import urlsplit

from flask import Blueprint, flash, jsonify, redirect, render_template, request, send_file, url_for

from app.collectors.runner import (
    run_all, start_background_collection, restart_background_collection,
    cancel_background_collection, get_collection_status,
)
from app.collectors.keywords import (
    BUILTIN_TERM_LABELS, CUSTOM_SETTING_KEYS, DEFAULT_EXCLUDE_KEYWORDS,
    clean_keyword_lines, evaluate, get_custom_keywords, get_exclude_keywords,
)
from app.collectors.jobtech import QUERIES as JOBTECH_QUERIES, security_role_text
from app.company_import import (
    CATEGORIES as COMPANY_CATEGORIES,
    OPPORTUNITY_TYPES as COMPANY_OPPORTUNITY_TYPES,
    STATUSES as COMPANY_STATUSES,
    normalize_company_name,
    normalize_website,
)
from app.db import get_connection
from app.opportunity_utils import canonicalize_url, content_hash
from app.company_monitor import (
    delete_serpapi_key,
    get_serpapi_key,
    get_monitor_lookback_months,
    LOOKBACK_MONTH_CHOICES,
    LOOKBACK_SETTING_KEY,
    run_company_monitor,
    store_serpapi_key,
    _monthly_cap,
)
from app.material_ingest import (
    MAX_FILE_BYTES,
    MAX_LINKS_PER_BATCH,
    MAX_TEXT_CHARS,
    ExtractionError,
    draft_json,
    extract_company_records,
    extract_document,
    fetch_public_page,
    validate_public_link,
)

bp = Blueprint("main", __name__)

STATUSES = ["Ny", "Intressant", "Kontaktad", "Avslutad"]
CATEGORIES = ["Blue Team", "Red Team", "Övrig IT-säkerhet"]
LIA_TYPE = "LIA / Praktik"
OPPORTUNITY_TYPES = [LIA_TYPE]
SOURCES = ["Manuell", "LinkedIn (manuell)", "RSS", "Karriärsida", "Jobbportal", "Sökmotor"]

# Färgklass per inriktning.
CATEGORY_CLASSES = {
    "Blue Team": "cat-soc",
    "Red Team": "cat-cyber",
    "Övrig IT-säkerhet": "cat-natverk",
}


def _content_hash(title: str, company: str, url: str) -> str:
    """Hash för dubblettkontroll med canonical URL."""
    return content_hash(title, company, url)


def _date_label(created_at: str) -> str:
    """'Idag', 'Igår' eller datumet – för visning i gränssnittet."""
    try:
        d = datetime.fromisoformat(created_at).date()
    except (ValueError, TypeError):
        return created_at or ""
    today = datetime.now().date()
    if d == today:
        return "Idag"
    if (today - d).days == 1:
        return "Igår"
    return d.strftime("%Y-%m-%d")


def _decorate(rows) -> list[dict]:
    """Lägg till visningsfält (färgklass + datumetikett) på databasrader."""
    out = []
    for r in rows:
        o = dict(r)
        o["cat_class"] = CATEGORY_CLASSES.get(o.get("category") or "", "cat-ovrigt")
        o["date_label"] = _date_label(o.get("created_at"))
        today = datetime.now().date()
        deadline = (o.get("deadline_date") or "")[:10]
        published = (o.get("published_at") or "")[:10]
        if deadline and deadline < today.isoformat():
            o["freshness_label"] = "Sista ansökningsdag passerad"
            o["freshness_state"] = "expired"
        else:
            try:
                age = (today - datetime.strptime(published, "%Y-%m-%d").date()).days if published else None
            except ValueError:
                age = None
            if age is not None and age > 60:
                o["freshness_label"] = "Äldre annons · kontrollera att den är aktuell"
                o["freshness_state"] = "stale"
            else:
                o["freshness_label"] = ""
                o["freshness_state"] = "current"
        out.append(o)
    return out


def _back(fallback: str = "main.overview"):
    """Tillbaka till sidan användaren kom från (eller fallback)."""
    return redirect(request.referrer or url_for(fallback))


def _get_setting(key: str, default: str = "") -> str:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT value FROM settings WHERE key = ?", (key,)
        ).fetchone()
    return row[0] if row else default


COMPANY_STATUS_LABELS = {
    "active_opportunity": "Aktuell möjlighet (bekräfta själv)",
    "ended_opportunity": "Avslutad möjlighet",
    "historical_signal": "Historisk företagssignal",
    "potential_employer": "Potentiell arbetsgivare",
}


def _clean_http_url(value: str) -> str:
    value = (value or "").strip()
    if not value:
        return ""
    candidate = value if re.match(r"^https?://", value, re.I) else f"https://{value}"
    try:
        parsed = urlsplit(candidate)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
            return "!invalid!"
        if parsed.username or parsed.password:
            return "!invalid!"
    except ValueError:
        return "!invalid!"
    return candidate


def _matching_companies(conn, company_name: str, website: str) -> list[dict]:
    normalized_name = normalize_company_name(company_name)
    normalized_website = normalize_website(website)
    clauses, params = [], []
    if normalized_name:
        clauses.append("normalized_name = ?")
        params.append(normalized_name)
    if normalized_website:
        clauses.append("normalized_website = ?")
        params.append(normalized_website)
    if not clauses:
        return []
    rows = conn.execute(
        "SELECT id, name, website, location, county FROM companies WHERE "
        + " OR ".join(clauses) + " ORDER BY name, id",
        params,
    ).fetchall()
    return [dict(row) for row in rows]


@bp.route("/")
def overview():
    """Översikt över LIA- och praktikmöjligheter."""
    with get_connection() as conn:
        new_count = conn.execute(
            "SELECT COUNT(*) FROM opportunities WHERE status='Ny' AND opportunity_type=? AND deleted_at IS NULL", (LIA_TYPE,)
        ).fetchone()[0]
        contacted_count = conn.execute(
            "SELECT COUNT(*) FROM opportunities WHERE status='Kontaktad' AND opportunity_type=? AND deleted_at IS NULL", (LIA_TYPE,)
        ).fetchone()[0]
        new_today = conn.execute(
            "SELECT COUNT(*) FROM opportunities WHERE date(created_at)=date('now') AND opportunity_type=? AND deleted_at IS NULL", (LIA_TYPE,)
        ).fetchone()[0]
        total = conn.execute(
            "SELECT COUNT(*) FROM opportunities WHERE opportunity_type=? AND deleted_at IS NULL", (LIA_TYPE,)
        ).fetchone()[0]
        auto_import_urls = [row[0] for row in conn.execute(
            "SELECT url FROM job_page_sources WHERE active=1 AND auto_import=1 ORDER BY name COLLATE NOCASE"
        ).fetchall()]
        builtin_auto_urls = [row[0] for row in conn.execute(
            "SELECT url FROM job_page_sources WHERE active=1 AND auto_import=1 AND is_builtin=1"
        ).fetchall()]
        if auto_import_urls:
            url_marks = ",".join("?" for _ in auto_import_urls)
            if builtin_auto_urls:
                builtin_marks = ",".join("?" for _ in builtin_auto_urls)
                priority_order = (
                    f"CASE WHEN url IN ({builtin_marks}) THEN 0 "
                    f"WHEN url IN ({url_marks}) THEN 1 ELSE 2 END"
                )
                priority_params = [*builtin_auto_urls, *auto_import_urls]
            else:
                priority_order = f"CASE WHEN url IN ({url_marks}) THEN 0 ELSE 1 END"
                priority_params = list(auto_import_urls)
            latest_lia = _decorate(conn.execute(
                f"""SELECT * FROM opportunities WHERE opportunity_type=? AND deleted_at IS NULL
                    ORDER BY {priority_order}, created_at DESC, id DESC LIMIT 5""",
                [LIA_TYPE, *priority_params],
            ).fetchall())
        else:
            latest_lia = _decorate(conn.execute(
                "SELECT * FROM opportunities WHERE opportunity_type=? AND deleted_at IS NULL ORDER BY created_at DESC, id DESC LIMIT 5",
                (LIA_TYPE,),
            ).fetchall())
        raw_lia_candidates = conn.execute(
            """SELECT id, title, company, source_name, source_url, description, discovered_at
               FROM job_source_candidates WHERE status='new'
               ORDER BY discovered_at DESC, id DESC LIMIT 150"""
        ).fetchall()
        watched_company_count = conn.execute("SELECT COUNT(*) FROM company_monitoring WHERE active=1").fetchone()[0]
        unread_company_update_count = conn.execute(
            """SELECT COUNT(*) FROM company_updates u WHERE u.status='new' AND u.update_type IN ('event','opportunity')
               AND EXISTS (SELECT 1 FROM company_monitoring m WHERE m.company_id=u.company_id AND m.active=1)"""
        ).fetchone()[0]
        latest_company_events = conn.execute(
            """SELECT u.id, u.update_type, u.title, u.source_url, u.published_at, u.discovered_at,
                      c.id AS company_id, c.name AS company_name
               FROM company_updates u JOIN companies c ON c.id=u.company_id
               WHERE u.status='new' AND u.update_type='event'
                 AND EXISTS (SELECT 1 FROM company_monitoring m WHERE m.company_id=u.company_id AND m.active=1)
               ORDER BY u.discovered_at DESC LIMIT 4"""
        ).fetchall()
        latest_company_opportunities = conn.execute(
            """SELECT u.id, u.update_type, u.title, u.source_url, u.published_at, u.discovered_at,
                      c.id AS company_id, c.name AS company_name
               FROM company_updates u JOIN companies c ON c.id=u.company_id
               WHERE u.status='new' AND u.update_type='opportunity'
                 AND EXISTS (SELECT 1 FROM company_monitoring m WHERE m.company_id=u.company_id AND m.active=1)
               ORDER BY u.discovered_at DESC LIMIT 3"""
        ).fetchall()
        apply_opportunities = conn.execute(
            """SELECT * FROM opportunities WHERE status='Intressant' AND deleted_at IS NULL
               ORDER BY updated_at DESC, created_at DESC LIMIT 4"""
        ).fetchall()
        followup_opportunities = conn.execute(
            """SELECT * FROM opportunities WHERE status='Kontaktad' AND deleted_at IS NULL
               ORDER BY updated_at DESC, created_at DESC LIMIT 4"""
        ).fetchall()
        next_reminders = conn.execute(
            """SELECT r.id,r.title,r.due_date,'company' AS reminder_type,
                      r.company_id,NULL AS opportunity_id,NULL AS opportunity_type,c.name AS context_name
               FROM company_reminders r JOIN companies c ON c.id=r.company_id
               WHERE r.status='pending' AND date(r.due_date)<=date('now','+7 day')
               UNION ALL
               SELECT r.id,r.title,r.due_date,'opportunity' AS reminder_type,
                      NULL AS company_id,r.opportunity_id,o.opportunity_type,
                      COALESCE(NULLIF(o.company,''),o.title) AS context_name
               FROM opportunity_reminders r JOIN opportunities o ON o.id=r.opportunity_id
               WHERE r.status='pending' AND o.deleted_at IS NULL
                 AND date(r.due_date)<=date('now','+7 day')
               ORDER BY 3,1 LIMIT 8"""
        ).fetchall()
        inbox_saved_count = conn.execute(
            "SELECT COUNT(*) FROM opportunities WHERE status='Ny' AND deleted_at IS NULL"
        ).fetchone()[0]
        inbox_job_candidate_count = conn.execute(
            "SELECT COUNT(*) FROM job_source_candidates WHERE status='new'"
        ).fetchone()[0]
        inbox_company_candidate_count = conn.execute(
            """SELECT COUNT(*) FROM company_updates u WHERE u.status='new' AND u.update_type IN ('event','opportunity')
               AND EXISTS (SELECT 1 FROM company_monitoring m WHERE m.company_id=u.company_id AND m.active=1)"""
        ).fetchone()[0]

    latest_lia_candidates = []
    excluded_keywords = get_exclude_keywords()
    custom_keywords = get_custom_keywords()
    for row in raw_lia_candidates:
        candidate = dict(row)
        score, area, opportunity_type = evaluate(
            candidate["title"], candidate["description"],
            exclude_kw=excluded_keywords, custom_keywords=custom_keywords,
            security_description=security_role_text(candidate["description"]),
        )
        if score and opportunity_type == LIA_TYPE:
            candidate.update(relevance_score=score, category=area, opportunity_type=opportunity_type)
            latest_lia_candidates.append(candidate)
            if len(latest_lia_candidates) >= 3:
                break

    return render_template(
        "index.html", page="overview", new_count=new_count,
        contacted_count=contacted_count, new_today=new_today, latest_lia=latest_lia,
        latest_lia_candidates=latest_lia_candidates,
        apply_opportunities=_decorate(apply_opportunities),
        followup_opportunities=_decorate(followup_opportunities),
        next_reminders=[dict(row) for row in next_reminders],
        today_iso=date.today().isoformat(),
        inbox_count=inbox_saved_count + inbox_job_candidate_count + inbox_company_candidate_count,
        watched_company_count=watched_company_count,
        unread_company_update_count=unread_company_update_count,
        latest_company_events=latest_company_events,
        latest_company_opportunities=latest_company_opportunities,
        lookback_months=get_monitor_lookback_months(),
        lookback_choices=LOOKBACK_MONTH_CHOICES,
    )


def _opportunity_dashboard(opportunity_type: str, page: str):
    q = request.args.get("q", "").strip()[:200]
    status = request.args.get("status", "").strip()
    area = request.args.get("area", "").strip()
    flagged_only = request.args.get("flagged") == "1"
    view = request.args.get("view", "active")
    if view not in {"active", "deleted"}:
        view = "active"
    sort = request.args.get("sort", "new")
    if status not in STATUSES:
        status = ""
    if area not in CATEGORIES:
        area = ""
    if sort not in {"new", "company", "status", "relevance"}:
        sort = "new"

    clauses = ["o.opportunity_type=?"]
    clauses.append("o.deleted_at IS NOT NULL" if view == "deleted" else "o.deleted_at IS NULL")
    params = [opportunity_type]
    if q:
        clauses.append("(o.title LIKE ? OR o.company LIKE ? OR o.description LIKE ? OR o.notes LIKE ? OR o.source LIKE ? OR o.location LIKE ?)")
        term = f"%{q}%"
        params.extend([term] * 6)
    if status:
        clauses.append("o.status=?")
        params.append(status)
    if area:
        clauses.append("o.category=?")
        params.append(area)
    if flagged_only:
        clauses.append("o.flagged=1")

    order_by = {
        "new": "o.created_at DESC, o.id DESC",
        "company": "COALESCE(linked_company_name, o.company, o.title) COLLATE NOCASE, o.created_at DESC",
        "status": "CASE o.status WHEN 'Ny' THEN 0 WHEN 'Intressant' THEN 1 WHEN 'Kontaktad' THEN 2 ELSE 3 END, o.updated_at DESC, o.created_at DESC",
        "relevance": "o.relevance_score DESC, o.created_at DESC",
    }[sort]
    with get_connection() as conn:
        rows = _decorate(conn.execute(
            f"""SELECT o.*, c.id AS linked_company_id, c.name AS linked_company_name
                FROM opportunities o LEFT JOIN companies c ON c.id=o.company_id
                WHERE {' AND '.join(clauses)} ORDER BY {order_by}""", params
        ).fetchall())
        total = conn.execute(
            "SELECT COUNT(*) FROM opportunities WHERE opportunity_type=? AND deleted_at IS NULL",
            (opportunity_type,),
        ).fetchone()[0]
        deleted_count = conn.execute(
            "SELECT COUNT(*) FROM opportunities WHERE opportunity_type=? AND deleted_at IS NOT NULL",
            (opportunity_type,),
        ).fetchone()[0]
        status_counts = {row["status"]: row["n"] for row in conn.execute(
            "SELECT status,COUNT(*) AS n FROM opportunities WHERE opportunity_type=? AND deleted_at IS NULL GROUP BY status",
            (opportunity_type,),
        ).fetchall()}
        flagged_count = conn.execute(
            "SELECT COUNT(*) FROM opportunities WHERE opportunity_type=? AND deleted_at IS NULL AND flagged=1",
            (opportunity_type,),
        ).fetchone()[0]
        companies = [dict(row) for row in conn.execute(
            "SELECT id,name,website,location FROM companies ORDER BY name COLLATE NOCASE"
        ).fetchall()]
        opportunity_ids = [row["id"] for row in rows]
        opportunity_reminders = {}
        if opportunity_ids:
            marks = ",".join("?" for _ in opportunity_ids)
            for reminder in conn.execute(
                f"""SELECT id,opportunity_id,title,due_date FROM opportunity_reminders
                    WHERE status='pending' AND opportunity_id IN ({marks})
                    ORDER BY due_date,id""", opportunity_ids,
            ).fetchall():
                opportunity_reminders.setdefault(reminder["opportunity_id"], []).append(dict(reminder))

    for row in rows:
        row["reminders"] = opportunity_reminders.get(row["id"], [])

    page_title = "LIA / praktik"
    return render_template(
        "lia_dashboard.html", page=page, opportunities=rows, total=total,
        status_counts=status_counts, flagged_count=flagged_count, deleted_count=deleted_count,
        q=q, status=status, area=area, flagged_only=flagged_only, sort=sort, view=view,
        categories=CATEGORIES, statuses=STATUSES, companies=companies,
        today_iso=date.today().isoformat(),
        opportunity_type=opportunity_type, page_title=page_title,
        page_icon="🎓",
    )


@bp.route("/lia")
def lia_dashboard():
    """Samlad arbetsyta för LIA- och praktikplatser."""
    return _opportunity_dashboard(LIA_TYPE, "lia")


@bp.route("/mojlighet/<int:opp_id>/anteckningar", methods=["POST"])
def save_opportunity_notes(opp_id: int):
    notes = request.form.get("notes", "").strip()[:5000]
    with get_connection() as conn:
        row = conn.execute(
            "SELECT opportunity_type FROM opportunities WHERE id=?", (opp_id,)
        ).fetchone()
        if not row or row["opportunity_type"] not in OPPORTUNITY_TYPES:
            return "Möjligheten hittades inte.", 404
        conn.execute(
            "UPDATE opportunities SET notes=?,updated_at=datetime('now') WHERE id=?",
            (notes, opp_id),
        )
        conn.commit()
    return redirect("/lia")


@bp.route("/mojlighet/<int:opp_id>/paminnelse", methods=["POST"])
def add_opportunity_reminder(opp_id: int):
    due_date = request.form.get("due_date", "").strip()
    try:
        due_date = date.fromisoformat(due_date).isoformat()
    except ValueError:
        flash("Välj ett giltigt datum för uppföljningspåminnelsen.")
        return redirect(request.referrer or url_for("main.lia_dashboard"))
    requested_return = request.form.get("return_to", "")
    valid_returns = {url_for("main.lia_dashboard"),
                     url_for("main.inbox"), url_for("main.overview")}
    with get_connection() as conn:
        opportunity = conn.execute(
            "SELECT title,opportunity_type FROM opportunities WHERE id=? AND deleted_at IS NULL",
            (opp_id,),
        ).fetchone()
        if not opportunity or opportunity["opportunity_type"] not in OPPORTUNITY_TYPES:
            return "Möjligheten hittades inte.", 404
        title = request.form.get("title", "").strip()[:220]
        if not title:
            title = f"Följ upp: {opportunity['title']}"[:220]
        conn.execute(
            "INSERT INTO opportunity_reminders (opportunity_id,title,due_date) VALUES (?,?,?)",
            (opp_id, title, due_date),
        )
        conn.commit()
    flash("Uppföljningspåminnelsen sparades.")
    if requested_return in valid_returns:
        return redirect(requested_return)
    return redirect(url_for("main.lia_dashboard"))


@bp.route("/mojlighet/paminnelse/<int:reminder_id>/klar", methods=["POST"])
def complete_opportunity_reminder(reminder_id: int):
    with get_connection() as conn:
        conn.execute(
            "UPDATE opportunity_reminders SET status='done',completed_at=datetime('now') WHERE id=? AND status='pending'",
            (reminder_id,),
        )
        conn.commit()
    flash("Uppföljningspåminnelsen markerades som klar.")
    return_to = request.form.get("return_to", "")
    if return_to in {url_for("main.overview"), url_for("main.inbox"),
                     url_for("main.lia_dashboard")}:
        return redirect(return_to)
    return redirect(url_for("main.overview"))


@bp.route("/mojlighet/<int:opp_id>/foretag", methods=["POST"])
def link_opportunity_company(opp_id: int):
    choice = request.form.get("company_id", "").strip()
    company_name = request.form.get("company_name", "").strip()[:200]
    website = _clean_http_url(request.form.get("website", ""))
    location = request.form.get("location", "").strip()[:160]
    if website == "!invalid!":
        flash("Företagswebbplatsen måste vara en giltig http- eller https-adress.")
        return redirect(request.referrer or url_for("main.lia_dashboard"))

    with get_connection() as conn:
        opportunity = conn.execute(
            "SELECT company,opportunity_type FROM opportunities WHERE id=?", (opp_id,)
        ).fetchone()
        if not opportunity or opportunity["opportunity_type"] not in OPPORTUNITY_TYPES:
            return "Möjligheten hittades inte.", 404
        company_id = None
        if choice and choice != "new":
            try:
                company_id = int(choice)
            except ValueError:
                company_id = None
            company = conn.execute(
                "SELECT id,name FROM companies WHERE id=?", (company_id,)
            ).fetchone() if company_id else None
            if not company:
                flash("Välj ett företag i registret eller skapa ett nytt.")
                return redirect(request.referrer or url_for("main.lia_dashboard"))
            company_id, company_name = company["id"], company["name"]
        else:
            company_name = company_name or (opportunity["company"] or "").strip()
            if not company_name:
                flash("Ange företagsnamn innan du skapar en företagsprofil.")
                return redirect(request.referrer or url_for("main.lia_dashboard"))
            normalized_name = normalize_company_name(company_name)
            normalized_website = normalize_website(website)
            match = conn.execute(
                """SELECT id,name FROM companies WHERE normalized_name=?
                   OR (? != '' AND normalized_website=?) ORDER BY id LIMIT 1""",
                (normalized_name, normalized_website, normalized_website),
            ).fetchone()
            if match:
                company_id, company_name = match["id"], match["name"]
            else:
                cursor = conn.execute(
                    """INSERT INTO companies
                       (name,normalized_name,website,normalized_website,location)
                       VALUES (?,?,?,?,?)""",
                    (company_name, normalized_name, website or None,
                     normalized_website or None, location or None),
                )
                company_id = cursor.lastrowid
        conn.execute(
            "UPDATE opportunities SET company_id=?,company=?,updated_at=datetime('now') WHERE id=?",
            (company_id, company_name, opp_id),
        )
        conn.commit()

    flash(f"{company_name} kopplades till företaget i LIA Radar.")
    return redirect("/lia")


@bp.route("/inkorg")
def inbox():
    """Unified, searchable review queue with independent pagination per section."""
    q = request.args.get("q", "").strip()[:200]
    track = request.args.get("track", "all")
    if track not in {"all", "lia"}:
        track = "all"
    area = request.args.get("area", "")
    if area not in CATEGORIES:
        area = ""
    sort = request.args.get("sort", "newest")
    if sort not in {"newest", "oldest"}:
        sort = "newest"
    page_size = 20

    def page_number(key):
        try:
            return max(1, int(request.args.get(key, "1")))
        except (TypeError, ValueError):
            return 1

    page_keys = {key: page_number(key) for key in ("saved_page", "jobs_page", "company_page")}
    saved_where = ["deleted_at IS NULL", "status='Ny'"]
    saved_params = []
    jobs_where = ["status='new'", "opportunity_type=?"]
    jobs_params = [LIA_TYPE]
    company_where = ["u.status='new'", "u.update_type IN ('event','opportunity')",
                     "EXISTS (SELECT 1 FROM company_monitoring m WHERE m.company_id=u.company_id AND m.active=1)"]
    company_params = []
    if track == "lia":
        saved_where.append("opportunity_type=?")
        saved_params.append(LIA_TYPE)
        jobs_where.append("opportunity_type=?")
        jobs_params.append(LIA_TYPE)
    if area:
        saved_where.append("category=?")
        saved_params.append(area)
        jobs_where.append("category=?")
        jobs_params.append(area)
    if q:
        like = f"%{q}%"
        saved_where.append("(title LIKE ? OR company LIKE ? OR source LIKE ? OR location LIKE ? OR notes LIKE ?)")
        saved_params.extend([like] * 5)
        jobs_where.append("(title LIKE ? OR company LIKE ? OR source_name LIKE ? OR description LIKE ?)")
        jobs_params.extend([like] * 4)
        company_where.append("(u.title LIKE ? OR u.snippet LIKE ? OR u.source_name LIKE ? OR c.name LIKE ? OR u.provider LIKE ?)")
        company_params.extend([like] * 5)

    direction = "ASC" if sort == "oldest" else "DESC"
    order_saved = f"created_at {direction},id {direction}"
    order_candidates = f"discovered_at {direction},id {direction}"

    def pagination(key, total):
        pages = max(1, (total + page_size - 1) // page_size)
        page = min(page_keys[key], pages)
        base_args = {k: v for k, v in request.args.items() if k in {"q", "track", "area", "sort"} and v}
        def make_url(target):
            args = dict(base_args)
            args.update(page_keys)
            args[key] = target
            return url_for("main.inbox", **args)
        return {"page": page, "pages": pages, "total": total,
                "first": (page - 1) * page_size + 1 if total else 0,
                "last": min(page * page_size, total),
                "prev_url": make_url(page - 1) if page > 1 else None,
                "next_url": make_url(page + 1) if page < pages else None}

    with get_connection() as conn:
        saved_total = conn.execute(
            f"SELECT COUNT(*) FROM opportunities WHERE {' AND '.join(saved_where)}", saved_params
        ).fetchone()[0]
        saved_pagination = pagination("saved_page", saved_total)
        saved_rows = conn.execute(
            f"SELECT * FROM opportunities WHERE {' AND '.join(saved_where)} ORDER BY {order_saved} LIMIT ? OFFSET ?",
            [*saved_params, page_size, (saved_pagination['page'] - 1) * page_size],
        ).fetchall()

        jobs_total = conn.execute(
            f"SELECT COUNT(*) FROM job_source_candidates WHERE {' AND '.join(jobs_where)}", jobs_params
        ).fetchone()[0]
        jobs_pagination = pagination("jobs_page", jobs_total)
        job_candidates = conn.execute(
            f"""SELECT id,title,company,source_name,source_url,description AS snippet,
                       discovered_at,category,opportunity_type,relevance_score
                FROM job_source_candidates WHERE {' AND '.join(jobs_where)}
                ORDER BY {order_candidates} LIMIT ? OFFSET ?""",
            [*jobs_params, page_size, (jobs_pagination['page'] - 1) * page_size],
        ).fetchall()

        company_total = conn.execute(
            f"""SELECT COUNT(*) FROM company_updates u JOIN companies c ON c.id=u.company_id
                WHERE {' AND '.join(company_where)}""", company_params
        ).fetchone()[0]
        company_pagination = pagination("company_page", company_total)
        company_candidates = conn.execute(
            f"""SELECT u.id,u.company_id,u.update_type,u.title,u.snippet,u.source_name,u.source_url,
                       u.provider,u.published_at,u.discovered_at,u.status,c.name AS company_name
                FROM company_updates u JOIN companies c ON c.id=u.company_id
                WHERE {' AND '.join(company_where)}
                ORDER BY u.discovered_at {direction},u.id {direction} LIMIT ? OFFSET ?""",
            [*company_params, page_size, (company_pagination['page'] - 1) * page_size],
        ).fetchall()

    return render_template(
        "inbox.html", page="inbox", saved_opportunities=_decorate(saved_rows),
        job_candidates=[dict(row) for row in job_candidates],
        company_candidates=[dict(row) for row in company_candidates],
        counts={"saved": saved_total, "job_candidates": jobs_total, "company_candidates": company_total},
        paginations={"saved": saved_pagination, "jobs": jobs_pagination, "company": company_pagination},
        q=q, track=track, area=area, sort=sort, categories=CATEGORIES,
    )


@bp.route("/sok")
def search():
    """Sök nu: sök, filtrera, lägg till och hantera möjligheter."""
    q = request.args.get("q", "").strip()
    status = request.args.get("status", "").strip()
    area = request.args.get("area", "").strip()
    track = "lia"
    flagged_only = request.args.get("flagged") == "1"
    requested_return_to = request.args.get("return_to", "")
    inbox_return = requested_return_to == url_for("main.inbox")
    raw_review_signal = request.args.get("review_signal", "").strip()
    raw_review_source_candidate = request.args.get("review_source_candidate", "").strip()
    try:
        review_signal_id = int(raw_review_signal) if raw_review_signal else None
    except ValueError:
        review_signal_id = None
    try:
        review_source_candidate_id = int(raw_review_source_candidate) if raw_review_source_candidate else None
    except ValueError:
        review_source_candidate_id = None

    selected_types = OPPORTUNITY_TYPES
    type_marks = ",".join("?" for _ in selected_types)
    area_marks = ",".join("?" for _ in CATEGORIES)
    query = f"SELECT * FROM opportunities WHERE opportunity_type IN ({type_marks}) AND category IN ({area_marks}) AND deleted_at IS NULL"
    params: list = [*selected_types, *CATEGORIES]
    if q:
        query += " AND (title LIKE ? OR company LIKE ? OR description LIKE ? OR notes LIKE ?)"
        like = f"%{q}%"
        params += [like, like, like, like]
    if status:
        query += " AND status = ?"
        params.append(status)
    if area:
        query += " AND category = ?"
        params.append(area)
    if flagged_only:
        query += " AND flagged = 1"
    query += " ORDER BY flagged DESC, created_at DESC"

    with get_connection() as conn:
        rows = _decorate(conn.execute(query, params).fetchall())
        candidate_query = """SELECT u.id AS signal_id, u.title, u.snippet, u.source_url,
                                   u.source_name, u.provider, u.discovered_at, c.name AS company
                            FROM company_updates u JOIN companies c ON c.id=u.company_id
                            WHERE u.update_type='opportunity' AND u.status='new'"""
        candidate_params = []
        if q:
            candidate_query += " AND (u.title LIKE ? OR u.snippet LIKE ? OR c.name LIKE ?)"
            like = f"%{q}%"
            candidate_params.extend([like, like, like])
        candidate_query += " ORDER BY u.discovered_at DESC LIMIT 150"
        candidate_rows = [dict(row) for row in conn.execute(candidate_query, candidate_params).fetchall()]
        for candidate in candidate_rows:
            candidate["candidate_kind"] = "company_update"
        source_query = """SELECT id AS signal_id, title, company, description AS snippet,
                                 source_url, source_name, discovered_at
                          FROM job_source_candidates WHERE status='new'"""
        source_params = []
        if q:
            source_query += " AND (title LIKE ? OR description LIKE ? OR company LIKE ?)"
            like = f"%{q}%"
            source_params.extend([like, like, like])
        source_query += " ORDER BY discovered_at DESC LIMIT 150"
        source_rows = [dict(row) for row in conn.execute(source_query, source_params).fetchall()]
        for candidate in source_rows:
            candidate["candidate_kind"] = "job_source"
        candidate_rows.extend(source_rows)
        candidate_rows.sort(key=lambda item: item.get("discovered_at") or "", reverse=True)
        candidate_rows = candidate_rows[:200]
        review_row = None
        if review_signal_id:
            review_row = conn.execute(
                """SELECT u.id AS signal_id, u.title, u.snippet, u.source_url,
                          u.source_name, u.provider, u.discovered_at, c.name AS company
                   FROM company_updates u JOIN companies c ON c.id=u.company_id
                   WHERE u.id=? AND u.update_type='opportunity' AND u.status='new'""",
                (review_signal_id,),
            ).fetchone()
        elif review_source_candidate_id:
            review_row = conn.execute(
                """SELECT id AS signal_id, title, company, description AS snippet,
                          source_url, source_name, discovered_at
                   FROM job_source_candidates WHERE id=? AND status='new'""",
                (review_source_candidate_id,),
            ).fetchone()
            if review_row:
                review_row = dict(review_row)
                review_row["candidate_kind"] = "job_source"
        categories = CATEGORIES

    exclude_keywords = get_exclude_keywords()
    custom_keywords = get_custom_keywords()
    company_candidates = []
    for candidate in candidate_rows:
        score, matched_area, matched_type = evaluate(
            candidate["title"], candidate["snippet"], exclude_kw=exclude_keywords,
            custom_keywords=custom_keywords,
        )
        if not score or matched_type not in selected_types:
            continue
        if status and status != "Ny":
            continue
        if area and matched_area != area:
            continue
        if flagged_only:
            continue
        candidate.update(category=matched_area, opportunity_type=matched_type, relevance_score=score)
        company_candidates.append(candidate)

    review_draft = None
    if review_row:
        review_draft = dict(review_row)
        score, matched_area, matched_type = evaluate(
            review_draft["title"], review_draft["snippet"], exclude_kw=exclude_keywords,
            custom_keywords=custom_keywords,
        )
        if score and matched_type in OPPORTUNITY_TYPES:
            review_draft.update(
                category=matched_area, opportunity_type=matched_type,
                source=("Jobbportal" if review_draft.get("candidate_kind") == "job_source"
                        else "Karriärsida" if review_draft.get("provider") == "Company website"
                        else review_draft["source_name"]),
                location=review_draft.get("location", ""),
            )
        else:
            review_draft = None

    return render_template(
        "search.html",
        page="search",
        opportunities=rows,
        company_candidates=company_candidates,
        review_draft=review_draft,
        q=q,
        status=status,
        area=area,
        track=track,
        flagged_only=flagged_only,
        categories=categories,
        categories_all=CATEGORIES,
        opportunity_types=OPPORTUNITY_TYPES,
        sources=SOURCES,
        statuses=STATUSES,
        inbox_return=inbox_return,
    )



def _render_material_inbox(error=""):
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT id, source_type, source_name, source_url, status, extraction_note, draft_json, created_at "
            "FROM material_imports ORDER BY CASE status WHEN 'needs_review' THEN 0 ELSE 1 END, created_at DESC LIMIT 60"
        ).fetchall()
    items = []
    for row in rows:
        item = dict(row)
        try:
            item["company_count"] = len(json.loads(item.get("draft_json") or "{}").get("companies", []))
        except (ValueError, TypeError):
            item["company_count"] = 0
        items.append(item)
    return render_template("material_inbox.html", page="material", items=items, error=error)


def _store_material(source_type, source_name, source_url, text, note="", company_records=None):
    text = (text or "")[:MAX_TEXT_CHARS]
    source_name = (source_name or "Manuell källa")[:220]
    source_url = (source_url or "")[:2048]
    digest_payload = source_type + "|" + source_url.casefold() + "|" + source_name.casefold() + "|" + text
    if company_records:
        digest_payload += "|" + json.dumps(company_records, ensure_ascii=False, sort_keys=True)
    digest = hashlib.sha256(digest_payload.encode("utf-8")).hexdigest()
    draft = json.loads(draft_json(text, source_name, source_url))
    if company_records:
        draft["companies"] = company_records[:500]
        note = note or f"{len(draft['companies'])} företagsrader identifierades. Granska innan du sparar i registret."
    draft = json.dumps(draft, ensure_ascii=False)
    with get_connection() as conn:
        cur = conn.execute(
            """INSERT OR IGNORE INTO material_imports
               (source_type, source_name, source_url, extracted_text, draft_json, content_hash, extraction_note)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (source_type, source_name, source_url or None, text, draft, digest, (note or "")[:500] or None),
        )
        conn.commit()
        return cur.rowcount == 1


@bp.route("/material", methods=["GET", "POST"])
def material_inbox():
    """Import local documents and user-submitted public links into a review inbox."""
    if request.method == "GET":
        return _render_material_inbox()

    uploads = [f for f in request.files.getlist("files") if f and f.filename]
    if len(uploads) > 10:
        return _render_material_inbox("Välj högst 10 dokument per import.")
    total_size = 0
    imported = duplicates = 0
    messages = []
    for upload in uploads:
        try:
            data = upload.stream.read(MAX_FILE_BYTES + 1)
            total_size += len(data)
            if total_size > 20 * 1024 * 1024:
                messages.append("Sammanlagd dokumentstorlek får vara högst 20 MB. Resterande filer hoppades över.")
                break
            title, text = extract_document(upload.filename, data)
            company_records = extract_company_records(upload.filename, data, text)
            if len(company_records) < 2:
                company_records = []
            if company_records:
                note = f"{len(company_records)} arbetsgivarrader hittades automatiskt. Öppna Granska lista för att kontrollera och importera dem."
            elif not text:
                note = "Ingen text hittades. Skannade PDF:er kräver OCR och lösenordsskyddade filer stöds inte."
            elif upload.filename.lower().endswith(".pdf"):
                note = "PDF-texten lästes, men ingen arbetsgivartabell kunde identifieras automatiskt. Kontrollera att PDF:en har markerbar text och tydliga kolumnrubriker. Texten finns kvar att granska manuellt."
            else:
                note = ""
            if _store_material("document", title or upload.filename, "", text, note, company_records):
                imported += 1
            else:
                duplicates += 1
        except ExtractionError as exc:
            messages.append(f"{upload.filename[:120]}: {exc}")

    raw_links = request.form.get("links", "")
    links = [line.strip() for line in raw_links.splitlines() if line.strip()]
    if len(links) > MAX_LINKS_PER_BATCH:
        messages.append(f"Högst {MAX_LINKS_PER_BATCH} länkar kan importeras åt gången; överskjutande länkar hoppades över.")
        links = links[:MAX_LINKS_PER_BATCH]
    for raw_url in links:
        try:
            url = validate_public_link(raw_url)
            host = urlsplit(url).hostname or "Manuell länk"
            if host.lower().endswith("linkedin.com"):
                saved = _store_material(
                    "manual_link", host, url, "",
                    "LinkedIn hämtas inte automatiskt. Öppna länken manuellt och klistra in ett relevant utdrag om du vill analysera det.",
                )
            else:
                try:
                    title, text, final_url = fetch_public_page(url)
                    saved = _store_material("web_link", title or host, final_url, text)
                    if not text:
                        messages.append(f"{host}: sidan gav ingen läsbar text; länken har sparats för manuell granskning.")
                except ExtractionError as exc:
                    saved = _store_material("manual_link", host, url, "", str(exc))
                    messages.append(f"{host}: länken sparades utan automatisk hämtning — {exc}")
            if saved:
                imported += 1
            else:
                duplicates += 1
        except ExtractionError as exc:
            messages.append(f"Länk hoppades över: {exc}")

    if imported:
        flash(f"{imported} materialpost(er) lades i importkorgen för granskning.")
    if duplicates:
        flash(f"{duplicates} dubblett(er) fanns redan och lades inte till igen.")
    for message in messages[:8]:
        flash(message)
    if not imported and not messages:
        return _render_material_inbox("Välj dokument eller klistra in minst en länk.")
    return redirect(url_for("main.material_inbox"))


def _bulk_material_rows(conn, companies, selections=None):
    rows = []
    selections = selections or []
    for index, source in enumerate(companies[:500]):
        record = {key: str(source.get(key, "") or "") for key in (
            "company_name", "website", "location", "county", "street_address", "contact_name",
            "contact_role", "contact_email", "contact_phone", "notes",
        )}
        matches = _matching_companies(conn, record["company_name"], record["website"])
        default_choice = f"match:{matches[0]['id']}" if len(matches) == 1 else ("new" if not matches else "")
        record["matches"] = matches
        record["choice"] = selections[index] if index < len(selections) else default_choice
        rows.append(record)
    return rows


def _render_bulk_material(item, rows, error=""):
    return render_template(
        "material_bulk_review.html", page="material", item=item, rows=rows, error=error,
    )


def _save_bulk_material(conn, item, companies):
    fields = (
        "company_name", "website", "location", "county", "street_address", "contact_name",
        "contact_role", "contact_email", "contact_phone", "notes", "company_choice",
    )
    posted = {field: request.form.getlist(field) for field in fields}
    count = len(companies)
    # Backward-compatible with reviewed forms created before address was added.
    if not posted["street_address"]:
        posted["street_address"] = [""] * count

    def render_posted(message):
        restored = []
        for index, source in enumerate(companies[:500]):
            row = {key: str(source.get(key, "") or "") for key in fields if key != "company_choice"}
            for field in fields:
                if index < len(posted[field]):
                    row[field if field != "company_choice" else "choice"] = posted[field][index]
            row["matches"] = _matching_companies(conn, row.get("company_name", ""), row.get("website", ""))
            row.setdefault("choice", "new" if not row["matches"] else "")
            restored.append(row)
        return _render_bulk_material(item, restored, message)

    if not count or count > 500 or any(len(posted[field]) != count for field in fields):
        return render_posted("Listan kunde inte valideras. Ladda om granskningen och försök igen.")

    rows = []
    for index in range(count):
        record = {field: posted[field][index].strip() for field in fields if field != "company_choice"}
        record["company_name"] = record["company_name"][:200]
        record["website"] = _clean_http_url(record["website"])
        record["location"] = record["location"][:160]
        record["county"] = record["county"][:120]
        record["street_address"] = record["street_address"][:300]
        record["contact_name"] = record["contact_name"][:200]
        record["contact_role"] = record["contact_role"][:160]
        record["contact_email"] = record["contact_email"][:254]
        record["contact_phone"] = record["contact_phone"][:80]
        record["notes"] = record["notes"][:1200]
        record["choice"] = posted["company_choice"][index]
        record["matches"] = _matching_companies(conn, record["company_name"], record["website"] if record["website"] != "!invalid!" else "")
        if not record["company_name"]:
            return render_posted(f"Rad {index + 1}: företagsnamn saknas.")
        if record["website"] == "!invalid!":
            return render_posted(f"Rad {index + 1}: webbplatsen måste vara en giltig http- eller https-adress.")
        if record["contact_email"] and not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", record["contact_email"]):
            return render_posted(f"Rad {index + 1}: e-postadressen verkar vara ogiltig.")
        rows.append(record)

    for index, row in enumerate(rows):
        match_ids = {str(match["id"]) for match in row["matches"]}
        choice = row["choice"]
        if choice != "new" and choice != "skip" and choice not in {f"match:{match_id}" for match_id in match_ids}:
            return render_posted(f"Välj ett giltigt beslut för {row['company_name']}.")
        if len(match_ids) > 1 and not choice:
            return render_posted(f"Välj en befintlig profil eller Ny profil för {row['company_name']}.")

    saved = skipped = 0
    for row in rows:
        if row["choice"] == "skip":
            skipped += 1
            continue
        match_id = int(row["choice"].split(":", 1)[1]) if row["choice"].startswith("match:") else None
        if match_id:
            current = conn.execute("SELECT * FROM companies WHERE id=?", (match_id,)).fetchone()
            incoming = {
                "website": None if row["website"] in ("", "!invalid!") else row["website"],
                "normalized_website": normalize_website(row["website"]) if row["website"] not in ("", "!invalid!") else None,
                "location": row["location"] or None,
                "county": row["county"] or None,
                "street_address": row["street_address"] or None,
                "contact_name": row["contact_name"] or None,
                "contact_role": row["contact_role"] or None,
                "contact_email": row["contact_email"] or None,
                "contact_phone": row["contact_phone"] or None,
                "notes": row["notes"] or None,
            }
            updates = {}
            conflicts = []
            if normalize_company_name(current["name"]) != normalize_company_name(row["company_name"]):
                conflicts.append(f"company_name={row['company_name']}")
            for field, value in incoming.items():
                if not value:
                    continue
                old = current[field]
                if not old:
                    updates[field] = value
                elif str(old).casefold() != str(value).casefold():
                    conflicts.append(f"{field}={value}")
            if conflicts:
                marker = f"[Import {item['source_name'][:100]} – alternativa uppgift] " + "; ".join(conflicts)
                old_notes = current["notes"] or ""
                updates["notes"] = (old_notes + "\n" + marker).strip()[:4000]
            if updates:
                assignments = ", ".join(f"{key}=?" for key in updates)
                conn.execute(f"UPDATE companies SET {assignments}, updated_at=datetime('now') WHERE id=?",
                             (*updates.values(), match_id))
        else:
            name = row["company_name"]
            website = row["website"] or None
            conn.execute(
                """INSERT INTO companies
                   (name, normalized_name, website, normalized_website, location, county, street_address,
                    contact_name, contact_role, contact_email, contact_phone, notes)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (name, normalize_company_name(name), website, normalize_website(website),
                 row["location"] or None, row["county"] or None, row["street_address"] or None,
                 row["contact_name"] or None, row["contact_role"] or None, row["contact_email"] or None,
                 row["contact_phone"] or None, row["notes"] or None),
            )
        saved += 1
    conn.execute("UPDATE material_imports SET status='saved', extracted_text='', draft_json='{}', updated_at=datetime('now') WHERE id=?", (item["id"],))
    conn.commit()
    flash(f"{saved} arbetsgivare lades till eller kompletterades i företagsregistret.")
    if skipped:
        flash(f"{skipped} rad(er) hoppades över enligt ditt val.")
    if any(row["choice"].startswith("match:") for row in rows):
        flash("Befintliga profiler ändrades inte i redan ifyllda fält; motstridiga importerade uppgifter lades i anteckningar.")
    return redirect(url_for("company.company_list"))


@bp.route("/material/<int:item_id>", methods=["GET", "POST"])
def review_material(item_id: int):
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM material_imports WHERE id = ?", (item_id,)).fetchone()
        if not row:
            return "Importen hittades inte.", 404
        if row["status"] != "needs_review":
            flash("Den här importposten är redan hanterad.")
            return redirect(url_for("main.material_inbox"))
        item = dict(row)
        try:
            draft = json.loads(item["draft_json"])
        except (ValueError, TypeError):
            draft = {}
        if isinstance(draft.get("companies"), list):
            companies = draft["companies"][:500]
            if request.method == "GET":
                rows = _bulk_material_rows(conn, companies)
                return _render_bulk_material(item, rows)
            return _save_bulk_material(conn, item, companies)
        if request.method == "GET":
            matches = _matching_companies(conn, draft.get("company_name", ""), draft.get("website", ""))
            return render_template(
                "material_review.html", page="material", item=item, draft=draft, matches=matches,
                categories=COMPANY_CATEGORIES, opportunity_types=COMPANY_OPPORTUNITY_TYPES,
                statuses=COMPANY_STATUSES, status_labels=COMPANY_STATUS_LABELS, error="",
            )

        draft = {
            "company_name": request.form.get("company_name", "").strip()[:200],
            "website": request.form.get("website", "").strip()[:300],
            "location": request.form.get("location", "").strip()[:160],
            "county": request.form.get("county", "").strip()[:120],
            "title": request.form.get("title", "").strip()[:220],
            "opportunity_type": request.form.get("opportunity_type", "").strip(),
            "source_name": item["source_name"][:160],
            "source_url": item["source_url"] or "",
            "published_date": request.form.get("published_date", "").strip(),
            "deadline_date": request.form.get("deadline_date", "").strip(),
            "start_date": request.form.get("start_date", "").strip(),
            "end_date": request.form.get("end_date", "").strip(),
            "contact": request.form.get("contact", "").strip()[:300],
            "summary": request.form.get("summary", "").strip()[:600],
            "notes": request.form.get("notes", "").strip()[:1200],
            "status": request.form.get("status", "").strip(),
            "categories": [c for c in request.form.getlist("categories") if c in COMPANY_CATEGORIES],
        }
        error = ""
        if not draft["company_name"] and not draft["title"]:
            error = "Ange minst företagsnamn eller titel."
        elif draft["status"] not in COMPANY_STATUSES:
            error = "Välj en giltig status."
        elif draft["opportunity_type"] not in ["", *COMPANY_OPPORTUNITY_TYPES]:
            error = "Välj LIA/praktik eller lämna typen tom."
        else:
            clean_website = _clean_http_url(draft["website"])
            if clean_website == "!invalid!":
                error = "Företagets webbplats måste vara en giltig http- eller https-adress."
            else:
                draft["website"] = clean_website
        if not error:
            for field in ("published_date", "deadline_date", "start_date", "end_date"):
                if draft[field]:
                    try:
                        datetime.strptime(draft[field], "%Y-%m-%d")
                    except ValueError:
                        error = "Datum måste vara giltiga datum."
                        break
        if error:
            matches = _matching_companies(conn, draft["company_name"], draft["website"])
            return render_template(
                "material_review.html", page="material", item=item, draft=draft, matches=matches,
                categories=COMPANY_CATEGORIES, opportunity_types=COMPANY_OPPORTUNITY_TYPES,
                statuses=COMPANY_STATUSES, status_labels=COMPANY_STATUS_LABELS, error=error,
            )

        matches = _matching_companies(conn, draft["company_name"], draft["website"])
        company_id = None
        choice = request.form.get("company_choice", "")
        if matches:
            match_ids = {str(company["id"]) for company in matches}
            if choice not in match_ids:
                return render_template(
                    "material_review.html", page="material", item=item, draft=draft, matches=matches,
                    categories=COMPANY_CATEGORIES, opportunity_types=COMPANY_OPPORTUNITY_TYPES,
                    statuses=COMPANY_STATUSES, status_labels=COMPANY_STATUS_LABELS,
                    error="Välj den befintliga företagsprofilen som ska kopplas till signalen.",
                )
            company_id = int(choice)
        elif draft["company_name"]:
            if choice not in ("", "new"):
                return render_template(
                    "material_review.html", page="material", item=item, draft=draft, matches=[],
                    categories=COMPANY_CATEGORIES, opportunity_types=COMPANY_OPPORTUNITY_TYPES,
                    statuses=COMPANY_STATUSES, status_labels=COMPANY_STATUS_LABELS,
                    error="Företagsvalet kunde inte verifieras.",
                )
            cursor = conn.execute(
                """INSERT INTO companies (name, normalized_name, website, normalized_website, location, county)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (draft["company_name"], normalize_company_name(draft["company_name"]),
                 draft["website"] or None, normalize_website(draft["website"]),
                 draft["location"] or None, draft["county"] or None),
            )
            company_id = cursor.lastrowid

        cursor = conn.execute(
            """INSERT INTO company_discoveries
               (company_id, title, opportunity_type, source_name, source_url, company_website,
                location, county, status, published_date, deadline_date, start_date, end_date,
                contact, summary, notes)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (company_id, draft["title"] or None, draft["opportunity_type"] or None,
             draft["source_name"] or None, draft["source_url"] or None, draft["website"] or None,
             draft["location"] or None, draft["county"] or None, draft["status"],
             draft["published_date"] or None, draft["deadline_date"] or None,
             draft["start_date"] or None, draft["end_date"] or None,
             draft["contact"] or None, draft["summary"] or None, draft["notes"] or None),
        )
        discovery_id = cursor.lastrowid
        for category in dict.fromkeys(draft["categories"]):
            conn.execute("INSERT INTO company_discovery_categories (discovery_id, category) VALUES (?, ?)",
                         (discovery_id, category))
        conn.execute("UPDATE material_imports SET status='saved', extracted_text='', draft_json='{}', updated_at=datetime('now') WHERE id=?", (item_id,))
        conn.commit()
    flash("Granskad import sparades som företagssignal. Originaldokumentet sparades inte.")
    if company_id:
        return redirect(url_for("company.company_profile", company_id=company_id))
    return redirect(url_for("main.material_inbox"))


@bp.route("/material/<int:item_id>/avvisa", methods=["POST"])
def dismiss_material(item_id: int):
    with get_connection() as conn:
        conn.execute("UPDATE material_imports SET status='dismissed', extracted_text='', draft_json='{}', updated_at=datetime('now') WHERE id=? AND status='needs_review'", (item_id,))
        conn.commit()
    flash("Importposten avvisades och extraherad text raderades.")
    return redirect(url_for("main.material_inbox"))


@bp.route("/material/<int:item_id>/ta-bort", methods=["POST"])
def delete_material(item_id: int):
    if request.form.get("confirm") != "yes":
        flash("Bekräfta permanent borttagning av importposten.")
        return redirect(url_for("main.material_inbox"))
    with get_connection() as conn:
        conn.execute("DELETE FROM material_imports WHERE id = ?", (item_id,))
        conn.commit()
    flash("Importposten och dess extraherade text har tagits bort permanent.")
    return redirect(url_for("main.material_inbox"))


@bp.route("/bevakning/api-nyckel", methods=["POST"])
def save_serpapi_key():
    value = request.form.get("api_key", "").strip()
    if not value or len(value) > 512:
        flash("Ange en giltig API-nyckel (högst 512 tecken).")
    elif store_serpapi_key(value):
        flash("Söknyckeln sparades i Windows Credential Manager. Den visas aldrig i appen.")
    else:
        flash("Nyckeln kunde inte sparas i Windows Credential Manager. Kontrollera installationen av systemets nyckelring.")
    return redirect(url_for("main.company_radar"))


@bp.route("/bevakning/api-nyckel/ta-bort", methods=["POST"])
def remove_serpapi_key():
    if delete_serpapi_key():
        flash("Sparad söknyckel togs bort från Windows Credential Manager.")
    else:
        flash("Ingen sparad nyckel kunde tas bort. Om en miljövariabel används måste den tas bort i Windows.")
    return redirect(url_for("main.company_radar"))


@bp.route("/bevakning", methods=["GET"])
def company_radar():
    status_filter = request.args.get("status", "new").strip()
    if status_filter not in {"new", "reviewed", "dismissed", "all"}:
        status_filter = "new"
    type_filter = request.args.get("type", "all").strip()
    if type_filter not in {"all", "event", "opportunity"}:
        type_filter = "all"
    sort_filter = request.args.get("sort", "new").strip()
    if sort_filter not in {"new", "old", "company", "title"}:
        sort_filter = "new"
    company_scope = request.args.get("companies", "watched").strip()
    if company_scope not in {"watched", "all"}:
        company_scope = "watched"
    raw_company_id = request.args.get("company_id", "all").strip()
    try:
        company_id_filter = int(raw_company_id) if raw_company_id != "all" else None
        if company_id_filter is not None and company_id_filter <= 0:
            company_id_filter = None
    except ValueError:
        company_id_filter = None
    query = """SELECT u.*, c.name AS company_name, c.id AS profile_id
               FROM company_updates u JOIN companies c ON c.id=u.company_id
               WHERE u.update_type IN ('event','opportunity')"""
    params = []
    if company_scope == "watched":
        query += " AND EXISTS (SELECT 1 FROM company_monitoring m WHERE m.company_id=u.company_id AND m.active=1)"
    if company_id_filter is not None:
        query += " AND u.company_id=?"
        params.append(company_id_filter)
    if status_filter != "all":
        query += " AND u.status=?"
        params.append(status_filter)
    if type_filter != "all":
        query += " AND u.update_type=?"
        params.append(type_filter)
    order_by = {
        "new": "COALESCE(u.published_at,u.discovered_at) DESC",
        "old": "COALESCE(u.published_at,u.discovered_at) ASC",
        "company": "c.name COLLATE NOCASE ASC, COALESCE(u.published_at,u.discovered_at) DESC",
        "title": "u.title COLLATE NOCASE ASC",
    }[sort_filter]
    query += f" ORDER BY CASE u.status WHEN 'new' THEN 0 ELSE 1 END, {order_by} LIMIT 250"
    with get_connection() as conn:
        updates = conn.execute(query, params).fetchall()
        watched = conn.execute(
            """SELECT c.id, c.name, c.location, m.last_checked, m.last_search_at, m.last_error,
                      (SELECT COUNT(*) FROM company_updates u WHERE u.company_id=c.id AND u.status='new' AND u.update_type IN ('event','opportunity')) AS new_count
               FROM company_monitoring m JOIN companies c ON c.id=m.company_id
               WHERE m.active=1 ORDER BY c.name COLLATE NOCASE"""
        ).fetchall()
        all_companies = conn.execute("SELECT id,name,location FROM companies ORDER BY name COLLATE NOCASE").fetchall()
        runs = conn.execute("SELECT * FROM company_monitor_runs ORDER BY id DESC LIMIT 10").fetchall()
        reminders = conn.execute(
            """SELECT r.*, c.name AS company_name FROM company_reminders r
               JOIN companies c ON c.id=r.company_id WHERE r.status='pending'
               ORDER BY r.due_date, r.id LIMIT 50"""
        ).fetchall()
        serpapi_calls = conn.execute(
            "SELECT calls FROM monitor_api_usage WHERE month=? AND provider='SerpApi Google Search'",
            (datetime.now().strftime("%Y-%m"),),
        ).fetchone()
    updates_by_type = {
        kind: [row for row in updates if row["update_type"] == kind]
        for kind in ("event", "opportunity")
    }
    return render_template(
        "company_radar.html", page="radar", updates=updates, updates_by_type=updates_by_type,
        watched=watched, all_companies=all_companies,
        company_options=watched if company_scope == "watched" else all_companies,
        company_id_filter=company_id_filter,
        runs=runs, reminders=reminders, status_filter=status_filter,
        type_filter=type_filter, sort_filter=sort_filter, company_scope=company_scope,
        serpapi_enabled=bool(get_serpapi_key()),
        serpapi_calls=serpapi_calls[0] if serpapi_calls else 0,
        serpapi_monthly_cap=_monthly_cap(),
        lookback_months=get_monitor_lookback_months(),
        lookback_choices=LOOKBACK_MONTH_CHOICES,
    )


@bp.route("/bevakning/kora", methods=["POST"])
def run_company_radar():
    return_to = request.form.get("return_to", "")
    allowed_return_paths = {url_for("main.overview"), url_for("main.company_radar")}
    if return_to not in allowed_return_paths:
        return_to = url_for("main.company_radar")
    raw_months = request.form.get("lookback_months", "").strip()
    try:
        lookback_months = int(raw_months) if raw_months else get_monitor_lookback_months()
    except ValueError:
        lookback_months = 0
    if lookback_months not in LOOKBACK_MONTH_CHOICES:
        flash("Välj ett giltigt tidsintervall för företagshändelser.")
        return redirect(return_to)
    with get_connection() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
            (LOOKBACK_SETTING_KEY, str(lookback_months)),
        )
        conn.commit()
    summary = run_company_monitor(max_companies=15, lookback_months=lookback_months)
    if summary["companies_checked"] == 0 and summary.get("website_companies_checked", 0) == 0:
        flash("Inga RSS-bevakade företag eller företagsprofiler med webbplats finns att kontrollera.")
    else:
        message = (
            f"Kontroll klar: {summary['companies_checked']} RSS-bevakade företag och "
            f"{summary.get('website_companies_checked', 0)} webbplatser kontrollerades; "
            f"{summary['new_updates']} nya signaler lades i granskningslistan."
        )
        if summary.get("website_pages_checked"):
            message += f" Webbplatssidor hämtade: {summary['website_pages_checked']}."
        if not get_serpapi_key():
            message += " Riktade jobb-/eventflöden och direktläsning användes; sök-API är inte konfigurerat."
        flash(message)
        for error in summary["errors"]:
            flash(error)
    return redirect(return_to)


@bp.route("/bevakning/uppdatering/<int:update_id>", methods=["POST"])
def update_company_signal_status(update_id: int):
    status = request.form.get("status", "")
    return_to = request.form.get("return_to", "")
    if return_to not in {url_for("main.company_radar"), url_for("main.search"), url_for("main.inbox")}:
        return_to = url_for("main.company_radar")
    if status not in {"reviewed", "dismissed", "new"}:
        flash("Ogiltig signalstatus.")
        return redirect(return_to)
    with get_connection() as conn:
        conn.execute("UPDATE company_updates SET status=? WHERE id=?", (status, update_id))
        conn.commit()
    flash("Företagssignalen uppdaterades.")
    return redirect(return_to)


@bp.route("/sok/kandidat/<int:candidate_id>/status", methods=["POST"])
def update_job_source_candidate_status(candidate_id: int):
    status = request.form.get("status", "")
    return_to = request.form.get("return_to", "")
    if return_to not in {url_for("main.search"), url_for("main.company_radar"), url_for("main.inbox")}:
        return_to = url_for("main.search")
    if status not in {"new", "reviewed", "dismissed"}:
        flash("Ogiltig kandidatstatus.")
        return redirect(return_to)
    with get_connection() as conn:
        conn.execute(
            "UPDATE job_source_candidates SET status=? WHERE id=?",
            (status, candidate_id),
        )
        conn.commit()
    flash("Webbkandidaten uppdaterades.")
    return redirect(return_to)


@bp.route("/bevakning/uppdatering/<int:update_id>/paminn", methods=["POST"])
def add_company_reminder(update_id: int):
    due_date = request.form.get("due_date", "").strip()
    try:
        datetime.strptime(due_date, "%Y-%m-%d")
    except ValueError:
        flash("Välj ett giltigt datum för påminnelsen.")
        return redirect(url_for("main.company_radar"))
    with get_connection() as conn:
        update = conn.execute(
            "SELECT id, company_id, title FROM company_updates WHERE id=?", (update_id,)
        ).fetchone()
        if not update:
            return "Företagssignalen hittades inte.", 404
        conn.execute(
            "INSERT INTO company_reminders (company_id, update_id, title, due_date) VALUES (?, ?, ?, ?)",
            (update["company_id"], update_id, update["title"][:220], due_date),
        )
        conn.commit()
    flash("Påminnelsen sparades. Den visas i LIA Radar och kan ge en Windows-notis vid bevakningskörning.")
    return redirect(url_for("main.company_radar"))


@bp.route("/bevakning/paminnelse/<int:reminder_id>/klar", methods=["POST"])
def complete_company_reminder(reminder_id: int):
    with get_connection() as conn:
        conn.execute(
            "UPDATE company_reminders SET status='done', completed_at=datetime('now') WHERE id=? AND status='pending'",
            (reminder_id,),
        )
        conn.commit()
    flash("Påminnelsen markerades som klar.")
    return_to = request.form.get("return_to", "")
    if return_to == url_for("main.overview"):
        return redirect(return_to)
    if return_to == url_for("main.inbox"):
        return redirect(return_to)
    return redirect(url_for("main.company_radar"))


@bp.route("/sparade")
def saved():
    """Backward-compatible redirect after removing the separate saved-items view."""
    return redirect(url_for("main.lia_dashboard"))


@bp.route("/installningar")
def settings():
    """Inställningar: källor, RSS-flöden, sökord, körlogg och datahantering."""
    with get_connection() as conn:
        total = conn.execute("SELECT COUNT(*) FROM opportunities").fetchone()[0]
        seed_count = conn.execute(
            "SELECT COUNT(*) FROM opportunities WHERE is_seed = 1"
        ).fetchone()[0]
        feeds = conn.execute(
            "SELECT * FROM feeds ORDER BY id"
        ).fetchall()
        job_page_sources = conn.execute(
            "SELECT * FROM job_page_sources ORDER BY name COLLATE NOCASE"
        ).fetchall()
        runs = conn.execute(
            "SELECT * FROM runs ORDER BY id DESC LIMIT 10"
        ).fetchall()

    run_list = [dict(row) for row in runs]
    latest_run_by_source = {}
    for run in run_list:
        latest_run_by_source.setdefault(run["source"], run)
    feed_list = []
    for row in feeds:
        feed = dict(row)
        feed["latest_run"] = latest_run_by_source.get(f"RSS: {feed['name']}")
        feed_list.append(feed)

    return render_template(
        "settings.html",
        page="settings",
        total=total,
        seed_count=seed_count,
        feeds=feed_list,
        job_page_sources=[dict(s) for s in job_page_sources],
        runs=run_list,
        jobtech_latest=latest_run_by_source.get("JobTech API (Arbetsförmedlingen)"),
        keywords_exclude=_get_setting("keywords_exclude", "\n".join(DEFAULT_EXCLUDE_KEYWORDS)),
        custom_keywords=get_custom_keywords(),
        builtin_term_labels=BUILTIN_TERM_LABELS,
        jobtech_queries=JOBTECH_QUERIES,
        collector_rss=_get_setting("collector_rss", "1") == "1",
        collector_jobtech=_get_setting("collector_jobtech", "1") == "1",
    )


@bp.route("/installningar/forsok-igen", methods=["POST"])
def retry_source():
    source_kind = request.form.get("source_kind", "").strip()
    if source_kind == "jobtech":
        from app.collectors.runner import retry_jobtech_source
        result = retry_jobtech_source()
        label = "JobTech"
    elif source_kind == "rss":
        try:
            feed_id = int(request.form.get("feed_id", ""))
        except ValueError:
            flash("Välj ett giltigt RSS-flöde.")
            return redirect(url_for("main.settings"))
        from app.collectors.runner import retry_rss_feed
        result = retry_rss_feed(feed_id)
        label = "RSS-flödet"
    elif source_kind == "job_page":
        try:
            source_id = int(request.form.get("source_id", ""))
        except ValueError:
            flash("Välj en giltig jobb-/LIA-sida.")
            return redirect(url_for("main.settings"))
        with get_connection() as conn:
            source = conn.execute("SELECT name,active FROM job_page_sources WHERE id=?", (source_id,)).fetchone()
        if not source or not source["active"]:
            flash("Sidan finns inte eller är inaktiv.")
            return redirect(url_for("main.settings"))
        from app.collectors.job_sources import scan_curated_job_pages
        result = scan_curated_job_pages(source_ids=[source_id])
        if result.get("errors"):
            flash("Kontrollen av sidan gav fel: " + "; ".join(result["errors"][:2]))
        else:
            flash(f"Kontroll klar för {source['name']}: {result['pages_checked']} sidor, {result['candidates_found']} träffar att granska.")
        return redirect(url_for("main.settings") + "#job-sources")
    else:
        flash("Okänd källa.")
        return redirect(url_for("main.settings"))
    if result.get("error"):
        flash(f"{label}: försöket misslyckades – {result['error']}")
    else:
        flash(f"{label}: kontroll klar, {result.get('found', 0)} träffar och {result.get('imported', 0)} nya möjligheter.")
    return redirect(url_for("main.settings") + "#source-runs")


@bp.route("/installningar/exportera-csv", methods=["GET"])
def export_opportunities_csv():
    """Download user-managed opportunities as a portable UTF-8 CSV."""
    columns = [
        ("title", "Rubrik"), ("company", "Företag"), ("opportunity_type", "Spår"),
        ("category", "Inriktning"), ("status", "Status"), ("location", "Ort"),
        ("url", "Källänk"), ("source", "Källa"), ("published_at", "Publicerad"),
        ("deadline_date", "Sista ansökningsdag"), ("notes", "Egna anteckningar"),
        ("created_at", "Tillagd"), ("deleted_at", "Borttagen"),
    ]
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT " + ",".join(key for key, _ in columns) + " FROM opportunities ORDER BY created_at DESC,id DESC"
        ).fetchall()
    def safe_csv_cell(value):
        text = str(value or "")
        first_nonspace = text.lstrip(" \t\r\n\ufeff")[:1]
        if first_nonspace in {"=", "+", "-", "@"}:
            # Spreadsheet programs may execute these as formulas even in quoted cells.
            return "'" + text
        return text

    output = StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(label for _, label in columns)
    writer.writerows([safe_csv_cell(row[key]) for key, _ in columns] for row in rows)
    payload = BytesIO(("\ufeff" + output.getvalue()).encode("utf-8"))
    payload.seek(0)
    return send_file(payload, mimetype="text/csv; charset=utf-8", as_attachment=True,
                     download_name="lia-radar-mojligheter.csv")


@bp.route("/installningar/backup", methods=["GET"])
def download_database_backup():
    """Download a consistent point-in-time SQLite backup without changing app data."""
    with get_connection() as source:
        target = sqlite3.connect(":memory:")
        try:
            source.backup(target)
            content = target.serialize()
        finally:
            target.close()
    filename = f"lia-radar-backup-{datetime.now().strftime('%Y%m%d-%H%M%S')}.db"
    return send_file(BytesIO(content), mimetype="application/vnd.sqlite3", as_attachment=True,
                     download_name=filename, max_age=0)


@bp.route("/hamta", methods=["POST"])
def collect():
    """Start a fresh run; replace an older run instead of making the user wait."""
    result = restart_background_collection(
        include_company_monitor=True, include_curated_sources=True, include_search_api=False,
    )
    if result == "started":
        flash("Ny sökning har startat. Grundresultaten visas först medan webbskanningen fortsätter.")
    elif result == "restarting":
        flash("Den gamla sökningen avbryts mellan sidhämtningar. Den nya startar direkt efteråt.")
    else:
        flash("Sökningen kunde inte startas just nu. Försök igen om en stund.")
    return _back("main.overview")


@bp.route("/hamta/avbryt", methods=["POST"])
def cancel_collection():
    if cancel_background_collection():
        flash("Avbrytning begärd. Pågående sidhämtning får slutföras och redan hämtade resultat sparas.")
    else:
        flash("Ingen sökning är igång.")
    return _back("main.overview")


@bp.route("/api/sokstatus")
def collection_status():
    return jsonify(get_collection_status())


@bp.route("/installningar/rss/lagg-till", methods=["POST"])
def add_feed():
    name = request.form.get("name", "").strip()
    url = request.form.get("url", "").strip()
    if not name or not url:
        flash("Namn och URL krävs för ett RSS-flöde.")
        return _back("main.settings")
    with get_connection() as conn:
        try:
            conn.execute("INSERT INTO feeds (name, url) VALUES (?, ?)", (name, url))
            conn.commit()
            flash("RSS-flöde tillagt.")
        except sqlite3.IntegrityError:
            flash("Det flödet finns redan.")
    return _back("main.settings")


def _valid_job_page_url(value: str) -> bool:
    """Accept only explicit public HTTPS page URLs; fetch layer checks DNS/robots/redirects."""
    try:
        parsed = urlsplit(value.strip())
        return bool(
            parsed.scheme.lower() == "https" and parsed.hostname and
            not parsed.username and not parsed.password and
            parsed.port in (None, 443) and "\\" not in value and
            len(value) <= 2048
        )
    except ValueError:
        return False


@bp.route("/installningar/jobbsidor/lagg-till", methods=["POST"])
def add_job_page_source():
    name = request.form.get("name", "").strip()
    url = request.form.get("url", "").strip()
    source_kind = request.form.get("source_kind", "listing")
    auto_import = 1 if request.form.get("auto_import") == "1" else 0
    if not name or len(name) > 160 or source_kind not in {"listing", "detail"} or not _valid_job_page_url(url):
        flash("Ange ett namn, typ och en säker HTTPS-URL till en offentlig jobb-/karriärsida.")
        return _back("main.settings")
    with get_connection() as conn:
        count = conn.execute("SELECT COUNT(*) FROM job_page_sources").fetchone()[0]
        if count >= 100:
            flash("Du kan ha högst 100 valda jobb-/LIA-sidor.")
        else:
            try:
                conn.execute(
                    "INSERT INTO job_page_sources (name, url, source_kind, auto_import) VALUES (?, ?, ?, ?)",
                    (name, url, source_kind, auto_import),
                )
                conn.commit()
                flash("Jobb-/LIA-sida tillagd. Den kontrolleras vid nästa sökning.")
            except sqlite3.IntegrityError:
                flash("Den URL:en finns redan i listan.")
    return _back("main.settings")


@bp.route("/installningar/jobbsidor/<int:source_id>/spara", methods=["POST"])
def update_job_page_source(source_id: int):
    name = request.form.get("name", "").strip()
    url = request.form.get("url", "").strip()
    source_kind = request.form.get("source_kind", "listing")
    auto_import = 1 if request.form.get("auto_import") == "1" else 0
    if not name or len(name) > 160 or source_kind not in {"listing", "detail"} or not _valid_job_page_url(url):
        flash("Ange ett namn, typ och en säker HTTPS-URL.")
        return _back("main.settings")
    with get_connection() as conn:
        try:
            conn.execute(
                "UPDATE job_page_sources SET name=?, url=?, source_kind=?, auto_import=?, updated_at=datetime('now') WHERE id=?",
                (name, url, source_kind, auto_import, source_id),
            )
            conn.commit()
            flash("Jobb-/LIA-sida uppdaterad.")
        except sqlite3.IntegrityError:
            flash("Den URL:en finns redan i listan.")
    return _back("main.settings")


@bp.route("/installningar/jobbsidor/<int:source_id>/toggle", methods=["POST"])
def toggle_job_page_source(source_id: int):
    with get_connection() as conn:
        conn.execute(
            "UPDATE job_page_sources SET active=1-active, updated_at=datetime('now') WHERE id=?",
            (source_id,),
        )
        conn.commit()
    flash("Jobb-/LIA-sidans status har ändrats.")
    return _back("main.settings")


@bp.route("/installningar/jobbsidor/<int:source_id>/ta-bort", methods=["POST"])
def delete_job_page_source(source_id: int):
    with get_connection() as conn:
        conn.execute("DELETE FROM job_page_sources WHERE id=?", (source_id,))
        conn.commit()
    flash("Jobb-/LIA-sida borttagen från listan.")
    return _back("main.settings")


@bp.route("/installningar/rss/<int:feed_id>/ta-bort", methods=["POST"])
def delete_feed(feed_id: int):
    with get_connection() as conn:
        conn.execute("DELETE FROM feeds WHERE id = ?", (feed_id,))
        conn.commit()
    flash("RSS-flöde borttaget.")
    return _back("main.settings")


@bp.route("/installningar/rss/<int:feed_id>/toggle", methods=["POST"])
def toggle_feed(feed_id: int):
    with get_connection() as conn:
        conn.execute("UPDATE feeds SET active = 1 - active WHERE id = ?", (feed_id,))
        conn.commit()
    return _back("main.settings")


@bp.route("/installningar/sokord", methods=["POST"])
def save_keywords():
    exclude_raw = request.form.get("keywords_exclude", "")
    if len(exclude_raw) > 4000:
        flash("Listan med undantagsord är för lång (max 4 000 tecken).")
        return _back("main.settings")
    with get_connection() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
            ("keywords_exclude", exclude_raw[:4000]),
        )
        for short_name, setting_key in CUSTOM_SETTING_KEYS.items():
            raw = request.form.get(f"custom_{short_name}", "")
            terms = clean_keyword_lines(raw)
            conn.execute(
                "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                (setting_key, "\n".join(terms)),
            )
        conn.commit()
    flash("Sök- och matchningsord sparade. Anpassade ord används i matchningen och som extra JobTech-sökningar.")
    return _back("main.settings")


@bp.route("/installningar/kallor", methods=["POST"])
def save_collectors():
    with get_connection() as conn:
        for key in ("collector_rss", "collector_jobtech"):
            value = "1" if request.form.get(key) else "0"
            conn.execute(
                "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                (key, value),
            )
        conn.commit()
    flash("Källinställningar sparade.")
    return _back("main.settings")


@bp.route("/installningar/radera-exempel", methods=["POST"])
def delete_seed():
    with get_connection() as conn:
        conn.execute("DELETE FROM opportunities WHERE is_seed = 1")
        conn.commit()
    flash("Exempeldata har tagits bort.")
    return _back("main.settings")


@bp.route("/add", methods=["POST"])
def add():
    requested_return_to = request.form.get("return_to", "")
    dashboard_return_to = requested_return_to if requested_return_to in {
        url_for("main.lia_dashboard")
    } else ""
    inbox_return_to = url_for("main.inbox") if requested_return_to == url_for("main.inbox") else ""
    safe_return_to = dashboard_return_to or inbox_return_to
    title = request.form.get("title", "").strip()
    if not title:
        flash("Titel krävs – ingenting sparades.")
        return redirect(safe_return_to) if safe_return_to else _back("main.search")

    company = request.form.get("company", "").strip()
    url = request.form.get("url", "").strip()
    source = request.form.get("source", "Manuell").strip() or "Manuell"
    # Store the concise title/source plus the user's own private notes, not copied ad text.
    description = ""
    notes = request.form.get("notes", "").strip()[:5000]
    location = request.form.get("location", "").strip()
    category = request.form.get("area", "").strip()
    opportunity_type = request.form.get("opportunity_type", "").strip()
    published_at = request.form.get("published_at", "").strip()
    deadline_date = request.form.get("deadline_date", "").strip()
    try:
        published_at = date.fromisoformat(published_at).isoformat() if published_at else ""
        deadline_date = date.fromisoformat(deadline_date).isoformat() if deadline_date else ""
    except ValueError:
        flash("Kontrollera att publicerings- och sista ansökningsdatum är giltiga.")
        return redirect(safe_return_to) if safe_return_to else _back("main.search")
    raw_signal_id = request.form.get("source_signal_id", "").strip()
    raw_candidate_id = request.form.get("source_candidate_id", "").strip()
    try:
        source_signal_id = int(raw_signal_id) if raw_signal_id else None
    except ValueError:
        source_signal_id = None
    try:
        source_candidate_id = int(raw_candidate_id) if raw_candidate_id else None
    except ValueError:
        source_candidate_id = None
    if category not in CATEGORIES or opportunity_type not in OPPORTUNITY_TYPES:
        flash("Välj en av de tre inriktningarna och ange LIA/praktik.")
        return redirect(safe_return_to) if safe_return_to else _back("main.search")
    normalized_url = canonicalize_url(url)
    content_hash = _content_hash(title, company, url)

    with get_connection() as conn:
        if normalized_url:
            existing = conn.execute(
                "SELECT id FROM opportunities WHERE content_hash=? OR normalized_url=? OR url=? LIMIT 1",
                (content_hash, normalized_url, url),
            ).fetchone()
        else:
            existing = conn.execute(
                "SELECT id FROM opportunities WHERE content_hash=?", (content_hash,)
            ).fetchone()
        if existing:
            flash("Dubblett: den möjligheten finns redan i listan.")
        else:
            conn.execute(
                """
                INSERT INTO opportunities
                    (title, company, url, normalized_url, source, description, notes, location,
                     category, opportunity_type, content_hash, published_at, deadline_date)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (title, company, url, normalized_url, source, description, notes, location,
                 category, opportunity_type, content_hash, published_at, deadline_date),
            )
            flash("Möjlighet tillagd.")
        if source_signal_id and conn.execute(
            """SELECT 1 FROM company_updates
               WHERE id=? AND update_type='opportunity' AND status='new' AND source_url=?""",
            (source_signal_id, url),
        ).fetchone():
            conn.execute(
                """UPDATE company_updates SET status='reviewed'
                   WHERE id=? AND update_type='opportunity' AND status='new' AND source_url=?""",
                (source_signal_id, url),
            )
        if source_candidate_id and conn.execute(
            """SELECT 1 FROM job_source_candidates
               WHERE id=? AND status='new' AND source_url=?""",
            (source_candidate_id, url),
        ).fetchone():
            conn.execute(
                "UPDATE job_source_candidates SET status='reviewed' WHERE id=? AND status='new' AND source_url=?",
                (source_candidate_id, url),
            )
        conn.commit()

    if source_signal_id or source_candidate_id:
        if request.form.get("return_to") == url_for("main.inbox"):
            return redirect(url_for("main.inbox"))
        return redirect(url_for(
            "main.search",
            track=request.form.get("return_track", "lia"),
            q=request.form.get("return_q", ""),
        ))
    if dashboard_return_to:
        return redirect(dashboard_return_to)
    return _back("main.search")


@bp.route("/status/<int:opp_id>", methods=["POST"])
def set_status(opp_id: int):
    status = request.form.get("status", "Ny")
    if status not in STATUSES:
        status = "Ny"
    with get_connection() as conn:
        conn.execute(
            "UPDATE opportunities SET status = ?, updated_at = datetime('now') WHERE id = ? AND deleted_at IS NULL",
            (status, opp_id),
        )
        conn.commit()
    return_to = request.form.get("return_to", "")
    if return_to in {url_for("main.lia_dashboard"), url_for("main.inbox")}:
        return redirect(return_to)
    return _back("main.search")


@bp.route("/flag/<int:opp_id>", methods=["POST"])
def toggle_flag(opp_id: int):
    with get_connection() as conn:
        conn.execute(
            "UPDATE opportunities SET flagged = 1 - flagged WHERE id = ? AND deleted_at IS NULL", (opp_id,)
        )
        conn.commit()
    return_to = request.form.get("return_to", "")
    if return_to in {url_for("main.lia_dashboard") }:
        return redirect(return_to)
    return _back("main.overview")


@bp.route("/delete/<int:opp_id>", methods=["POST"])
def delete(opp_id: int):
    with get_connection() as conn:
        conn.execute(
            "UPDATE opportunities SET deleted_at=datetime('now'),updated_at=datetime('now') WHERE id=? AND deleted_at IS NULL",
            (opp_id,),
        )
        conn.commit()
    flash("Möjligheten flyttades till Borttagna. Du kan återställa eller radera den permanent där.")
    return_to = request.form.get("return_to", "")
    if return_to in {url_for("main.lia_dashboard"), url_for("main.inbox")}:
        return redirect(return_to)
    return _back("main.search")


@bp.route("/mojlighet/<int:opp_id>/aterstall", methods=["POST"])
def restore_opportunity(opp_id: int):
    with get_connection() as conn:
        row = conn.execute(
            "SELECT opportunity_type FROM opportunities WHERE id=? AND deleted_at IS NOT NULL",
            (opp_id,),
        ).fetchone()
        if not row:
            return "Den borttagna möjligheten hittades inte.", 404
        conn.execute(
            "UPDATE opportunities SET deleted_at=NULL,updated_at=datetime('now') WHERE id=?",
            (opp_id,),
        )
        conn.commit()
    flash("Möjligheten återställdes.")
    return redirect(url_for(
        "main.lia_dashboard",
        view="deleted",
    ))


@bp.route("/mojlighet/<int:opp_id>/radera-permanent", methods=["POST"])
def delete_opportunity_permanently(opp_id: int):
    with get_connection() as conn:
        row = conn.execute(
            "SELECT opportunity_type FROM opportunities WHERE id=? AND deleted_at IS NOT NULL",
            (opp_id,),
        ).fetchone()
        if not row:
            return "Den borttagna möjligheten hittades inte.", 404
        conn.execute("DELETE FROM opportunities WHERE id=? AND deleted_at IS NOT NULL", (opp_id,))
        conn.commit()
    flash("Möjligheten raderades permanent.")
    return redirect(url_for(
        "main.lia_dashboard",
        view="deleted",
    ))
