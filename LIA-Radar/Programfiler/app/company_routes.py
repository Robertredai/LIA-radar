"""Company register, profiles, and CRUD for manually imported signals."""
import re
from datetime import datetime
from io import BytesIO
from pathlib import Path
from urllib.parse import urlsplit

from flask import Blueprint, flash, redirect, render_template, request, send_file, url_for

from app.company_monitor import get_monitor_lookback_months, run_company_monitor, LOOKBACK_MONTH_CHOICES
from app.company_import import (
    CATEGORIES,
    OPPORTUNITY_TYPES,
    STATUSES,
    normalize_company_name,
    normalize_website,
)
from app.db import get_connection
from app.map_data import get_company_counts, get_map_points, get_unmapped_companies

bp = Blueprint("company", __name__)
STATUS_LABELS = {
    "active_opportunity": "Aktuell möjlighet (bekräfta själv)",
    "ended_opportunity": "Avslutad möjlighet",
    "historical_signal": "Historisk företagssignal",
    "potential_employer": "Potentiell arbetsgivare",
}


def _http_url(value: str) -> str:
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


def _company_matches(conn, name: str, website: str, exclude_id: int | None = None) -> list[dict]:
    clauses, params = [], []
    norm_name = normalize_company_name(name)
    norm_website = normalize_website(website)
    if norm_name:
        clauses.append("normalized_name = ?")
        params.append(norm_name)
    if norm_website:
        clauses.append("normalized_website = ?")
        params.append(norm_website)
    if not clauses:
        return []
    query = "SELECT id, name, website, location, county FROM companies WHERE (" + " OR ".join(clauses) + ")"
    if exclude_id is not None:
        query += " AND id != ?"
        params.append(exclude_id)
    query += " ORDER BY name, id"
    return [dict(row) for row in conn.execute(query, params).fetchall()]


def _company_values(form):
    name = form.get("name", "").strip()[:200]
    website = _http_url(form.get("website", ""))
    location = form.get("location", "").strip()[:160]
    county = form.get("county", "").strip()[:120]
    street_address = form.get("street_address", "").strip()[:300]
    contact_name = form.get("contact_name", "").strip()[:200]
    contact_role = form.get("contact_role", "").strip()[:160]
    contact_email = form.get("contact_email", "").strip()[:254]
    contact_phone = form.get("contact_phone", "").strip()[:80]
    notes = form.get("notes", "").strip()[:2000]
    latitude_raw = form.get("latitude", "").strip()
    longitude_raw = form.get("longitude", "").strip()
    precision = form.get("coordinate_precision", "").strip()
    coordinate_source = form.get("coordinate_source", "").strip()[:120]

    if not name:
        return None, "Företagsnamn krävs."
    if website == "!invalid!":
        return None, "Webbplatsen måste vara en giltig http- eller https-adress."
    if contact_email and not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", contact_email):
        return None, "Kontaktens e-postadress verkar inte vara giltig."
    if bool(latitude_raw) != bool(longitude_raw):
        return None, "Ange både latitud och longitud, eller lämna båda tomma."

    latitude = longitude = None
    if latitude_raw:
        try:
            latitude, longitude = float(latitude_raw), float(longitude_raw)
        except ValueError:
            return None, "Koordinater måste vara numeriska värden."
        if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
            return None, "Koordinaterna ligger utanför giltigt latitud-/longitudintervall."
        if precision not in ("exact", "approximate"):
            return None, "Välj om koordinaterna är exakta eller ungefärliga."
    else:
        precision = ""
        coordinate_source = ""

    return {
        "name": name,
        "normalized_name": normalize_company_name(name),
        "website": website or None,
        "normalized_website": normalize_website(website) if website else None,
        "location": location or None,
        "county": county or None,
        "street_address": street_address or None,
        "contact_name": contact_name or None,
        "contact_role": contact_role or None,
        "contact_email": contact_email or None,
        "contact_phone": contact_phone or None,
        "latitude": latitude,
        "longitude": longitude,
        "coordinate_precision": precision or None,
        "coordinate_source": coordinate_source or None,
        "notes": notes or None,
    }, ""


def _company_form(company=None, error="", matches=None, mode="new"):
    company = dict(company or {})
    return render_template(
        "company_form.html",
        page="companies",
        company=company,
        error=error,
        matches=matches or [],
        mode=mode,
    )


def _validate_date(value: str) -> bool:
    if not value:
        return True
    try:
        datetime.strptime(value, "%Y-%m-%d")
        return True
    except ValueError:
        return False


def _signal_values(form):
    values = {
        "title": form.get("title", "").strip()[:220],
        "opportunity_type": form.get("opportunity_type", "").strip(),
        "source_name": form.get("source_name", "").strip()[:160],
        "source_url": _http_url(form.get("source_url", "")),
        "company_website": _http_url(form.get("company_website", "")),
        "location": form.get("location", "").strip()[:160],
        "county": form.get("county", "").strip()[:120],
        "status": form.get("status", "").strip(),
        "published_date": form.get("published_date", "").strip(),
        "deadline_date": form.get("deadline_date", "").strip(),
        "start_date": form.get("start_date", "").strip(),
        "end_date": form.get("end_date", "").strip(),
        "contact": form.get("contact", "").strip()[:300],
        "summary": form.get("summary", "").strip()[:600],
        "notes": form.get("notes", "").strip()[:1200],
        "categories": list(dict.fromkeys(
            item for item in form.getlist("categories") if item in CATEGORIES
        )),
    }
    if values["source_url"] == "!invalid!" or values["company_website"] == "!invalid!":
        return None, "Länk och företagswebbplats måste vara giltiga http- eller https-adresser."
    if values["status"] not in STATUSES:
        return None, "Välj en giltig status."
    if values["opportunity_type"] not in ("", *OPPORTUNITY_TYPES):
        return None, "Välj en giltig typ av möjlighet."
    if any(not _validate_date(values[key]) for key in ("published_date", "deadline_date", "start_date", "end_date")):
        return None, "Ange giltiga datum."
    try:
        values["company_id"] = int(form.get("company_id", "")) or None
    except ValueError:
        return None, "Välj ett giltigt företag eller lämna kopplingen tom."
    return values, ""


@bp.route("/foretag")
def company_list():
    q = request.args.get("q", "").strip()
    county = request.args.get("county", "").strip()
    sort = request.args.get("sort", "name")
    if sort not in {"name", "signals", "recent"}:
        sort = "name"
    recurring = request.args.get("recurring") == "1"

    order_by = {
        "name": "c.name COLLATE NOCASE ASC",
        "signals": "COALESCE(s.signal_count, 0) DESC, c.name COLLATE NOCASE ASC",
        "recent": "COALESCE(s.latest_signal, c.updated_at) DESC, c.name COLLATE NOCASE ASC",
    }[sort]
    query = """
        SELECT c.*, COALESCE(s.signal_count, 0) AS signal_count,
               COALESCE(s.active_count, 0) AS active_count,
               s.latest_signal, COALESCE(o.opportunity_count, 0) AS opportunity_count,
               COALESCE(m.active, 0) AS monitoring_active
        FROM companies c
        LEFT JOIN (
            SELECT company_id, COUNT(*) AS signal_count,
                   SUM(CASE WHEN status = 'active_opportunity' THEN 1 ELSE 0 END) AS active_count,
                   MAX(created_at) AS latest_signal
            FROM company_discoveries WHERE company_id IS NOT NULL GROUP BY company_id
        ) s ON s.company_id = c.id
        LEFT JOIN (
            SELECT company_id, COUNT(*) AS opportunity_count
            FROM opportunities WHERE company_id IS NOT NULL AND deleted_at IS NULL GROUP BY company_id
        ) o ON o.company_id = c.id
        LEFT JOIN company_monitoring m ON m.company_id = c.id
        WHERE 1 = 1
    """
    params = []
    if q:
        query += " AND (c.name LIKE ? OR c.website LIKE ? OR c.location LIKE ? OR c.county LIKE ? OR c.street_address LIKE ? OR c.contact_name LIKE ? OR c.contact_email LIKE ? OR c.contact_phone LIKE ?)"
        like = f"%{q}%"
        params.extend([like] * 8)
    if county:
        query += " AND c.county = ?"
        params.append(county)
    if recurring:
        query += " AND COALESCE(s.signal_count, 0) + COALESCE(o.opportunity_count, 0) >= 2"
    query += f" ORDER BY {order_by}, c.id ASC"

    with get_connection() as conn:
        companies = conn.execute(query, params).fetchall()
        counties = [row[0] for row in conn.execute(
            "SELECT DISTINCT county FROM companies WHERE county IS NOT NULL AND county != '' ORDER BY county COLLATE NOCASE"
        ).fetchall()]
        totals = conn.execute(
            "SELECT COUNT(*), SUM(CASE WHEN latitude IS NOT NULL AND longitude IS NOT NULL THEN 1 ELSE 0 END) FROM companies"
        ).fetchone()

    return render_template(
        "companies.html", page="companies", companies=companies, counties=counties,
        q=q, county=county, sort=sort, recurring=recurring,
        company_count=totals[0] or 0, mapped_count=totals[1] or 0,
    )


@bp.route("/foretag/exportera-pdf", methods=["GET"])
def export_companies_pdf():
    """Download every company and every companies-table column as a readable PDF."""
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_LEFT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import LongTable, Paragraph, SimpleDocTemplate, Spacer, TableStyle
    import reportlab
    from xml.sax.saxutils import escape

    with get_connection() as conn:
        column_info = conn.execute("PRAGMA table_info(companies)").fetchall()
        column_keys = [row["name"] for row in column_info]
        rows = conn.execute("SELECT * FROM companies ORDER BY name COLLATE NOCASE, id").fetchall()

    labels = {
        "id": "Företags-ID",
        "name": "Företagsnamn",
        "normalized_name": "Normaliserat namn",
        "website": "Webbplats",
        "normalized_website": "Normaliserad webbplats",
        "location": "Ort",
        "county": "Län",
        "street_address": "Gatuadress",
        "contact_name": "Kontaktperson",
        "contact_role": "Kontaktroll",
        "contact_email": "Kontaktens e-post",
        "contact_phone": "Kontaktens telefon",
        "latitude": "Latitud",
        "longitude": "Longitud",
        "coordinate_precision": "Koordinatprecision",
        "coordinate_source": "Koordinatkälla",
        "notes": "Anteckningar",
        "created_at": "Skapad",
        "updated_at": "Senast ändrad",
    }

    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer, pagesize=A4, rightMargin=40, leftMargin=40,
        topMargin=52, bottomMargin=42, title="Företagsregister – LIA Radar",
        author="LIA Radar",
    )
    styles = getSampleStyleSheet()
    font_regular, font_bold = "Helvetica", "Helvetica-Bold"
    fonts_dir = Path(reportlab.__file__).resolve().parent / "fonts"
    regular_font, bold_font = fonts_dir / "Vera.ttf", fonts_dir / "VeraBd.ttf"
    if regular_font.exists() and bold_font.exists():
        pdfmetrics.registerFont(TTFont("LiaVera", str(regular_font)))
        pdfmetrics.registerFont(TTFont("LiaVera-Bold", str(bold_font)))
        font_regular, font_bold = "LiaVera", "LiaVera-Bold"

    title_style = ParagraphStyle(
        "CompanyReportTitle", parent=styles["Title"], fontName=font_bold,
        fontSize=20, leading=25, textColor=colors.HexColor("#163b66"),
        alignment=TA_LEFT, spaceAfter=5,
    )
    subtitle_style = ParagraphStyle(
        "CompanyReportSubtitle", parent=styles["Normal"], fontName=font_regular,
        fontSize=9, leading=13, textColor=colors.HexColor("#53617b"), spaceAfter=16,
    )
    company_style = ParagraphStyle(
        "CompanyReportHeading", parent=styles["Heading2"], fontName=font_bold,
        fontSize=13, leading=17, textColor=colors.HexColor("#163b66"),
        spaceBefore=13, spaceAfter=5, keepWithNext=True,
    )
    cell_style = ParagraphStyle(
        "CompanyReportCell", parent=styles["BodyText"], fontName=font_regular,
        fontSize=8.5, leading=11, wordWrap="CJK", splitLongWords=True,
    )
    label_style = ParagraphStyle(
        "CompanyReportLabel", parent=cell_style, fontName=font_bold,
        textColor=colors.HexColor("#34445e"),
    )
    generated = datetime.now().strftime("%Y-%m-%d %H:%M")
    story = [
        Paragraph("Företagsregister", title_style),
        Paragraph(f"LIA Radar · {len(rows)} företag · Exporterat {escape(generated)}", subtitle_style),
    ]

    if not rows:
        story.append(Paragraph("Inga företag finns i registret.", styles["BodyText"]))
    else:
        for index, company in enumerate(rows):
            company_name = escape(str(company["name"] or "Företag utan namn"))
            story.append(Paragraph(f"{index + 1}. {company_name}", company_style))
            table_data = [[
                Paragraph("Fält", label_style),
                Paragraph("Värde", label_style),
            ]]
            for key in column_keys:
                value = company[key]
                if value is None or value == "":
                    display = "–"
                else:
                    display = escape(str(value)).replace("\r\n", "\n").replace("\n", "<br/>")
                table_data.append([
                    Paragraph(escape(labels.get(key, key)), label_style),
                    Paragraph(display, cell_style),
                ])
            table = LongTable(table_data, colWidths=[138, 377], repeatRows=1, splitByRow=1)
            table.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e8f1f8")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor("#163b66")),
                ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#c9d3df")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 7),
                ("RIGHTPADDING", (0, 0), (-1, -1), 7),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ("BACKGROUND", (0, 1), (0, -1), colors.HexColor("#f5f7fa")),
            ]))
            story.extend([table, Spacer(1, 12)])

    def draw_page(canvas, document):
        canvas.saveState()
        page_width, page_height = A4
        canvas.setStrokeColor(colors.HexColor("#d2dbe5"))
        canvas.setLineWidth(0.5)
        canvas.line(document.leftMargin, page_height - 34, page_width - document.rightMargin, page_height - 34)
        canvas.setFont(font_regular, 7.5)
        canvas.setFillColor(colors.HexColor("#53617b"))
        canvas.drawString(document.leftMargin, page_height - 26, "LIA Radar · Företagsregister")
        canvas.line(document.leftMargin, 30, page_width - document.rightMargin, 30)
        canvas.drawString(document.leftMargin, 18, f"Exporterat {generated}")
        canvas.drawRightString(page_width - document.rightMargin, 18, f"Sida {document.page}")
        canvas.restoreState()

    doc.build(story, onFirstPage=draw_page, onLaterPages=draw_page)
    buffer.seek(0)
    return send_file(
        buffer, mimetype="application/pdf", as_attachment=True,
        download_name=f"lia-radar-foretagsregister-{datetime.now():%Y%m%d}.pdf",
        max_age=0,
    )


@bp.route("/karta")
def company_map():
    points = get_map_points()
    unmapped = get_unmapped_companies()
    company_count, mapped_count = get_company_counts()
    with get_connection() as conn:
        counties = [row[0] for row in conn.execute(
            "SELECT DISTINCT county FROM companies WHERE county IS NOT NULL AND county != '' ORDER BY county COLLATE NOCASE"
        ).fetchall()]
    return render_template(
        "company_map.html", page="map", map_points=points, unmapped=unmapped,
        company_count=company_count, mapped_count=mapped_count, counties=counties,
        status_labels=STATUS_LABELS,
    )


@bp.route("/foretag/ny", methods=["GET", "POST"])
def company_new():

    if request.method == "GET":
        return _company_form()
    values, error = _company_values(request.form)
    if error:
        return _company_form(request.form, error, mode="new")

    with get_connection() as conn:
        matches = _company_matches(conn, values["name"], values["website"] or "")
        choice = request.form.get("duplicate_choice", "")
        if matches:
            ids = {str(row["id"]) for row in matches}
            if choice in ids:
                existing_id = int(choice)
                conn.execute(
                    """UPDATE companies SET
                       website=COALESCE(NULLIF(website, ''), ?),
                       normalized_website=COALESCE(normalized_website, ?),
                       location=COALESCE(NULLIF(location, ''), ?),
                       county=COALESCE(NULLIF(county, ''), ?),
                       street_address=COALESCE(NULLIF(street_address, ''), ?),
                       contact_name=COALESCE(NULLIF(contact_name, ''), ?),
                       contact_role=COALESCE(NULLIF(contact_role, ''), ?),
                       contact_email=COALESCE(NULLIF(contact_email, ''), ?),
                       contact_phone=COALESCE(NULLIF(contact_phone, ''), ?),
                       latitude=COALESCE(latitude, ?), longitude=COALESCE(longitude, ?),
                       coordinate_precision=COALESCE(coordinate_precision, ?),
                       coordinate_source=COALESCE(coordinate_source, ?),
                       notes=COALESCE(NULLIF(notes, ''), ?), updated_at=datetime('now')
                       WHERE id = ?""",
                    (
                        values["website"], values["normalized_website"], values["location"],
                        values["county"], values["street_address"], values["contact_name"], values["contact_role"],
                        values["contact_email"], values["contact_phone"],
                        values["latitude"], values["longitude"],
                        values["coordinate_precision"], values["coordinate_source"],
                        values["notes"], existing_id,
                    ),
                )
                conn.commit()
                flash("Befintlig profil vald. Endast tomma profilfält kompletterades.")
                return redirect(url_for("company.company_profile", company_id=existing_id))
            if choice != "separate":
                return _company_form(
                    {**values, "website": values["website"] or ""},
                    "En exakt namn- eller webbplatsmatch finns. Välj en befintlig profil, "
                    "eller bekräfta uttryckligen att detta är ett separat företag.",
                    matches=matches,
                    mode="new",
                )
        elif choice:
            return _company_form(values, "Företagsmatchningen kunde inte verifieras.", mode="new")

        cursor = conn.execute(
            """INSERT INTO companies
               (name, normalized_name, website, normalized_website, location, county, street_address,
                contact_name, contact_role, contact_email, contact_phone,
                latitude, longitude, coordinate_precision, coordinate_source, notes)
               VALUES (:name, :normalized_name, :website, :normalized_website, :location, :county, :street_address,
                       :contact_name, :contact_role, :contact_email, :contact_phone,
                       :latitude, :longitude, :coordinate_precision, :coordinate_source, :notes)""", 
            values,
        )
        company_id = cursor.lastrowid
        conn.commit()
    flash("Företagsprofil skapad.")
    return redirect(url_for("company.company_profile", company_id=company_id))


@bp.route("/foretag/<int:company_id>")
def company_profile(company_id: int):
    with get_connection() as conn:
        company = conn.execute("SELECT * FROM companies WHERE id = ?", (company_id,)).fetchone()
        if not company:
            return "Företaget hittades inte.", 404
        monitoring = conn.execute(
            "SELECT active, last_checked, last_search_at, last_error FROM company_monitoring WHERE company_id = ?",
            (company_id,),
        ).fetchone()
        discoveries = conn.execute(
            """SELECT d.*,
                      (SELECT GROUP_CONCAT(category, ' · ')
                       FROM company_discovery_categories dc WHERE dc.discovery_id = d.id) AS categories
               FROM company_discoveries d WHERE d.company_id = ?
               ORDER BY d.created_at DESC, d.id DESC""",
            (company_id,),
        ).fetchall()
        opportunities = conn.execute(
            "SELECT * FROM opportunities WHERE company_id = ? AND deleted_at IS NULL ORDER BY created_at DESC, id DESC",
            (company_id,),
        ).fetchall()
        company_updates = conn.execute(
            """SELECT * FROM company_updates WHERE company_id=? AND update_type IN ('event','opportunity')
               ORDER BY CASE status WHEN 'new' THEN 0 WHEN 'reviewed' THEN 1 ELSE 2 END,
                        COALESCE(published_at, discovered_at) DESC, id DESC LIMIT 40""",
            (company_id,),
        ).fetchall()

    updates_by_type = {
        kind: [dict(row) for row in company_updates if row["update_type"] == kind]
        for kind in ("event", "opportunity")
    }
    return render_template(
        "company_profile.html", page="companies", company=company,
        discoveries=discoveries, opportunities=opportunities, company_updates=company_updates,
        updates_by_type=updates_by_type,
        status_labels=STATUS_LABELS, monitoring=dict(monitoring) if monitoring else None,
        lookback_months=get_monitor_lookback_months(), lookback_choices=LOOKBACK_MONTH_CHOICES,
    )


@bp.route("/foretag/<int:company_id>/handelser/sok", methods=["POST"])
def search_company_events(company_id: int):
    with get_connection() as conn:
        exists = conn.execute("SELECT 1 FROM companies WHERE id=?", (company_id,)).fetchone()
    if not exists:
        return "Företaget hittades inte.", 404
    try:
        months = int(request.form.get("lookback_months", get_monitor_lookback_months()))
    except (TypeError, ValueError):
        months = get_monitor_lookback_months()
    if months not in LOOKBACK_MONTH_CHOICES:
        months = get_monitor_lookback_months()
    summary = run_company_monitor(
        lookback_months=months, company_ids=[company_id],
    )
    flash(
        f"Sökning för företaget klar: {summary['new_updates']} nya jobb-, praktik- eller eventträffar. "
        f"{summary['website_pages_checked']} webbsidor kontrollerades."
    )
    for error in summary.get("errors", []):
        flash(error)
    return redirect(url_for("company.company_profile", company_id=company_id) + "#foretagshandelser")


@bp.route("/foretag/<int:company_id>/redigera", methods=["GET", "POST"])
def company_edit(company_id: int):

    with get_connection() as conn:
        current = conn.execute("SELECT * FROM companies WHERE id = ?", (company_id,)).fetchone()
        if not current:
            return "Företaget hittades inte.", 404
        if request.method == "GET":
            return _company_form(dict(current), mode="edit")

        values, error = _company_values(request.form)
        if error:
            draft = dict(request.form)
            draft["id"] = company_id
            return _company_form(draft, error, mode="edit")
        matches = _company_matches(conn, values["name"], values["website"] or "", company_id)
        if matches:
            choice = request.form.get("duplicate_choice", "")
            if choice == "cancel":
                return redirect(url_for("company.company_profile", company_id=company_id))
            if choice != "separate":
                return _company_form(
                    {**values, "website": values["website"] or "", "id": company_id},
                    "En annan profil matchar exakt. Bekräfta om profilerna ska hållas separata, "
                    "eller avbryt och jämför profilerna först.",
                    matches=matches,
                    mode="edit",
                )
        conn.execute(
            """UPDATE companies SET name=:name, normalized_name=:normalized_name,
               website=:website, normalized_website=:normalized_website,
               location=:location, county=:county, street_address=:street_address,
               contact_name=:contact_name, contact_role=:contact_role,
               contact_email=:contact_email, contact_phone=:contact_phone,
               latitude=:latitude, longitude=:longitude,
               coordinate_precision=:coordinate_precision, coordinate_source=:coordinate_source,
               notes=:notes, updated_at=datetime('now') WHERE id=:id""", 
            {**values, "id": company_id},
        )
        conn.commit()
    flash("Företagsprofil uppdaterad.")
    return redirect(url_for("company.company_profile", company_id=company_id))


@bp.route("/foretag/<int:company_id>/ta-bort", methods=["POST"])
def company_delete(company_id: int):
    with get_connection() as conn:
        company = conn.execute("SELECT name FROM companies WHERE id = ?", (company_id,)).fetchone()
        if not company:
            return redirect(url_for("company.company_list"))
        if request.form.get("confirm") != "yes":
            flash("Bekräfta borttagningen innan företagsprofilen tas bort.")
            return redirect(url_for("company.company_profile", company_id=company_id))
        conn.execute("DELETE FROM companies WHERE id = ?", (company_id,))
        conn.commit()
    flash(f"Profilen {company['name']} togs bort. Länkade signaler och träffar finns kvar utan företagskoppling.")
    return redirect(url_for("company.company_list"))


@bp.route("/foretag/upptackt/<int:discovery_id>/redigera", methods=["GET", "POST"])
def edit_discovery(discovery_id: int):
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM company_discoveries WHERE id = ?", (discovery_id,)).fetchone()
        if not row:
            return "Företagssignalen hittades inte.", 404
        companies = conn.execute("SELECT id, name FROM companies ORDER BY name COLLATE NOCASE").fetchall()
        if request.method == "GET":
            item = dict(row)
            item["categories"] = [r[0] for r in conn.execute(
                "SELECT category FROM company_discovery_categories WHERE discovery_id = ? ORDER BY category",
                (discovery_id,),
            ).fetchall()]
            return render_template(
                "company_discovery_edit.html", page="material", item=item,
                companies=companies, categories=CATEGORIES, opportunity_types=OPPORTUNITY_TYPES,
                statuses=STATUSES, status_labels=STATUS_LABELS,
            )

        values, error = _signal_values(request.form)
        if error:
            draft = dict(request.form)
            draft["id"] = discovery_id
            draft["categories"] = request.form.getlist("categories")
            return render_template(
                "company_discovery_edit.html", page="material", item=draft,
                companies=companies, categories=CATEGORIES, opportunity_types=OPPORTUNITY_TYPES,
                statuses=STATUSES, status_labels=STATUS_LABELS, error=error,
            )
        if values["company_id"] is not None and not conn.execute(
            "SELECT 1 FROM companies WHERE id = ?", (values["company_id"],)
        ).fetchone():
            error = "Den valda företagsprofilen finns inte längre."
            draft = dict(request.form)
            draft["id"] = discovery_id
            draft["categories"] = request.form.getlist("categories")
            return render_template(
                "company_discovery_edit.html", page="material", item=draft,
                companies=companies, categories=CATEGORIES, opportunity_types=OPPORTUNITY_TYPES,
                statuses=STATUSES, status_labels=STATUS_LABELS, error=error,
            )

        conn.execute(
            """UPDATE company_discoveries SET company_id=?, title=?, opportunity_type=?,
               source_name=?, source_url=?, company_website=?, location=?, county=?, status=?,
               published_date=?, deadline_date=?, start_date=?, end_date=?, contact=?, summary=?,
               notes=?, updated_at=datetime('now') WHERE id=?""",
            (
                values["company_id"], values["title"] or None, values["opportunity_type"] or None,
                values["source_name"] or None, values["source_url"] or None,
                values["company_website"] or None, values["location"] or None,
                values["county"] or None, values["status"], values["published_date"] or None,
                values["deadline_date"] or None, values["start_date"] or None,
                values["end_date"] or None, values["contact"] or None,
                values["summary"] or None, values["notes"] or None, discovery_id,
            ),
        )
        conn.execute("DELETE FROM company_discovery_categories WHERE discovery_id = ?", (discovery_id,))
        for category in values["categories"]:
            conn.execute(
                "INSERT INTO company_discovery_categories (discovery_id, category) VALUES (?, ?)",
                (discovery_id, category),
            )
        target_company_id = values["company_id"]
        conn.commit()
    flash("Företagssignalen uppdaterad.")
    if target_company_id:
        return redirect(url_for("company.company_profile", company_id=target_company_id))
    return redirect(url_for("main.material_inbox"))


@bp.route("/foretag/upptackt/<int:discovery_id>/ta-bort", methods=["POST"])
def delete_discovery(discovery_id: int):
    with get_connection() as conn:
        row = conn.execute(
            "SELECT company_id FROM company_discoveries WHERE id = ?", (discovery_id,)
        ).fetchone()
        if not row:
            return redirect(url_for("main.material_inbox"))
        if request.form.get("confirm") != "yes":
            flash("Bekräfta borttagningen av företagssignalen.")
            if row["company_id"]:
                return redirect(url_for("company.company_profile", company_id=row["company_id"]))
            return redirect(url_for("main.material_inbox"))
        company_id = row["company_id"]
        conn.execute("DELETE FROM company_discoveries WHERE id = ?", (discovery_id,))
        conn.commit()
    flash("Företagssignalen har tagits bort.")
    if company_id:
        return redirect(url_for("company.company_profile", company_id=company_id))
    return redirect(url_for("main.material_inbox"))


@bp.route("/foretag/<int:company_id>/bevakning", methods=["POST"])
def toggle_company_monitoring(company_id: int):
    active = 1 if request.form.get("active") == "1" else 0
    with get_connection() as conn:
        exists = conn.execute("SELECT 1 FROM companies WHERE id=?", (company_id,)).fetchone()
        if not exists:
            return "Företaget hittades inte.", 404
        if active:
            conn.execute(
                "INSERT INTO company_monitoring (company_id, active) VALUES (?, 1) "
                "ON CONFLICT(company_id) DO UPDATE SET active=1, updated_at=datetime('now')",
                (company_id,),
            )
            flash("Företaget lades till i automatisk bevakning.")
        else:
            conn.execute(
                "UPDATE company_monitoring SET active=0, updated_at=datetime('now') WHERE company_id=?",
                (company_id,),
            )
            flash("Automatisk bevakning pausades. Historiska uppdateringar finns kvar.")
        conn.commit()
    return redirect(url_for("company.company_profile", company_id=company_id))
