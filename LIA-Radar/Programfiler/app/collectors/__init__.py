"""Insamlingskällor och standardinställningar för LIA Radar."""
import hashlib

from app.db import get_connection

DEFAULT_FEEDS = [
    (
        "Google News – Blue Team",
        "https://news.google.com/rss/search?q=(LIA+OR+praktik)+(SOC+OR+SIEM+OR+incident+response+OR+threat+hunting)&hl=sv&gl=SE&ceid=SE:sv",
    ),
    (
        "Google News – Red Team",
        "https://news.google.com/rss/search?q=(LIA+OR+praktik)+(penetration+testing+OR+ethical+hacking+OR+vulnerability+assessment+OR+security+testing)&hl=sv&gl=SE&ceid=SE:sv",
    ),
    (
        "Google News – Övrig IT-säkerhet",
        "https://news.google.com/rss/search?q=(LIA+OR+praktik)+(network+security+OR+cloud+security+OR+informationssäkerhet+OR+IT-säkerhetsanalys)&hl=sv&gl=SE&ceid=SE:sv",
    ),
    (
        "Bing News – Blue Team",
        "https://www.bing.com/news/search?q=(LIA+OR+praktik)+(SOC+OR+SIEM+OR+incident+response+OR+threat+hunting)&format=rss",
    ),
    (
        "Bing News – Red Team",
        "https://www.bing.com/news/search?q=(LIA+OR+praktik)+(penetration+testing+OR+ethical+hacking+OR+vulnerability+assessment)&format=rss",
    ),
    (
        "Bing News – Övrig IT-säkerhet",
        "https://www.bing.com/news/search?q=(LIA+OR+praktik)+(network+security+OR+cloud+security+OR+information+security)&format=rss",
    ),

]

OLD_DEFAULT_FEED_NAMES = {
    "Google News – LIA SOC-analytiker",
    "Google News – LIA IT-säkerhetstekniker",
    "Bing News – LIA SOC-analytiker",
    "Bing News – LIA IT-säkerhetstekniker",
    "Google News – LIA cybersäkerhet",
    "Google News – praktik cybersäkerhet",
    "Google News – praktik SOC",
    "Bing News – LIA IT-säkerhet",
    "Bing News – internship cybersecurity",
    "Bing News – LIA cybersäkerhet",
    "Bing News – praktik cybersäkerhet",
}

DEFAULT_JOB_PAGE_SOURCES = [
    (
        "Atea — Spontanansökan för LIA - Region Mitt",
        "https://www.atea.se/karriar/ledigt-jobb/?id=2909&type=Country",
        "detail",
        1,
    ),
]

MANUAL_LIA_PAGE_REFERENCES = [
    (
        "Praktikplatser inom Cybersäkerhet – LIA & praktik",
        "Praktik.se",
        "https://praktik.se/praktikplatser/tagg/cybersakerhet",
        "Manuellt tillagd sidreferens enligt användarens önskemål. Kategorisida för praktik inom cybersäkerhet; kontrollera länken för aktuella annonser. Detta är en sidreferens, inte en verifierad enskild praktikplats.",
    ),
    (
        "Karriär – Security Solution Scandinavia AB",
        "Security Solution Scandinavia AB",
        "https://securitysolution.se/om-oss/karriar",
        "Manuellt tillagd sidreferens enligt användarens önskemål. Karriärsida; kontrollera länken för aktuella LIA-annonser. Detta är en sidreferens, inte en verifierad enskild praktikplats.",
    ),
]

MANUAL_LIA_PAGE_SOURCES = [
    ("Tele2 — LIA/Praktik på Tele2 - Intresseanmälan", "https://emp.jobylon.com/jobs/252489-tele2-sweden-ab-liapraktik-pa-tele2-intresseanmalan/", "detail", 1, 1, ""),
    ("Onevinn — Internship & LIA Security Analyst", "https://www.onevinn.com/internship-lia-security-analyst", "detail", 1, 1, ""),
    ("Secify — Praktik/LIA Jönköping", "https://alion.io/job/secify-praktiklia", "detail", 1, 1, ""),
    ("Proact — LIA/Praktik öppen ansökan", "https://karriar.proact.se/jobs/8724759-lia-praktik-oppen-ansokan", "detail", 1, 1, ""),
    ("OptiTech — LIA & internships", "https://praktik.se/praktikplatser/data-it/lia-internships/de44497b-cad7-40db-8e7f-c597cf465ee8", "detail", 1, 1, ""),
    ("Security Solution — Karriär", "https://securitysolution.se/om-oss/karriar", "listing", 1, 1, ""),
    ("Praktik.se — Praktikplatser inom Cybersäkerhet", "https://praktik.se/praktikplatser/tagg/cybersakerhet", "listing", 1, 1, ""),
]

DEFAULT_SETTINGS = {
    "keywords_exclude": (
        "senior\nchef\nmanager\nledare\ngruppchef\nhead of\ndirector\n"
        "enhetschef\nteamledare\nlead\nprincipal"
    ),
    "collector_rss": "1",
    "collector_jobtech": "1",
}


def ensure_defaults() -> None:
    """Add missing defaults without deleting feeds or previously imported data."""
    with get_connection() as conn:
        for name, url in DEFAULT_FEEDS:
            conn.execute("INSERT OR IGNORE INTO feeds (name, url) VALUES (?, ?)", (name, url))
        for key, value in DEFAULT_SETTINGS.items():
            conn.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (key, value))

        # One-time first-launch cleanup: the release no longer searches or stores
        # junior roles. Preserve LIA/practice and all unrelated company data.
        cleaned = conn.execute(
            "SELECT 1 FROM settings WHERE key='lia_only_launch_cleanup_v1'"
        ).fetchone()
        if not cleaned:
            conn.execute("DELETE FROM opportunities WHERE opportunity_type='Juniorjobb'")
            conn.execute("DELETE FROM job_source_candidates WHERE opportunity_type='Juniorjobb'")
            conn.execute("DELETE FROM company_discoveries WHERE opportunity_type='Juniorjobb'")
            conn.execute("DELETE FROM settings WHERE key='keywords_custom_junior'")
            conn.execute("DELETE FROM feeds WHERE lower(name) LIKE '%junior%'")
            for name in OLD_DEFAULT_FEED_NAMES:
                conn.execute("DELETE FROM feeds WHERE name=?", (name,))
            for name, url in DEFAULT_FEEDS:
                current = conn.execute("SELECT id FROM feeds WHERE name=?", (name,)).fetchone()
                duplicate = conn.execute("SELECT id FROM feeds WHERE url=?", (url,)).fetchone()
                if current and duplicate and current[0] != duplicate[0]:
                    conn.execute("DELETE FROM feeds WHERE id=?", (current[0],))
                elif current:
                    conn.execute("UPDATE feeds SET url=? WHERE id=?", (url, current[0]))
            conn.execute(
                "INSERT INTO settings (key,value) VALUES ('lia_only_launch_cleanup_v1','1')"
            )

        # Revalidate legacy imported rows: older releases stored only the label
        # "LIA / Praktik", not the source text used to justify that label. Drop
        # auto-imported saved rows without an LIA marker in their title; pending
        # unconfirmed candidates are rechecked against role-only text so footer
        # links and generic site navigation cannot masquerade as an internship.
        strict_cleaned = conn.execute(
            "SELECT 1 FROM settings WHERE key='lia_only_strict_import_cleanup_v1'"
        ).fetchone()
        if not strict_cleaned:
            import re
            from app.collectors.jobtech import security_role_text
            from app.collectors.keywords import evaluate, get_custom_keywords, get_exclude_keywords

            title_lia_signal = re.compile(
                r"(?<!\w)(?:lia|praktik\w*|internship)(?!\w)",
                re.IGNORECASE,
            )
            for row in conn.execute(
                """SELECT id,title,source FROM opportunities
                   WHERE opportunity_type='LIA / Praktik'"""
            ).fetchall():
                if (row['source'] or '').casefold().startswith(('manuell', 'linkedin (manuell)')):
                    continue
                if not title_lia_signal.search(row['title'] or ''):
                    conn.execute("DELETE FROM opportunities WHERE id=?", (row['id'],))

            excluded = get_exclude_keywords()
            custom = get_custom_keywords()
            for row in conn.execute(
                """SELECT id,title,description FROM job_source_candidates
                   WHERE status='new'"""
            ).fetchall():
                score, _, kind = evaluate(
                    row['title'], row['description'], exclude_kw=excluded,
                    custom_keywords=custom,
                    security_description=security_role_text(row['description'] or ''),
                )
                if (not title_lia_signal.search(row['title'] or '')
                        or not score or kind != 'LIA / Praktik'):
                    conn.execute("DELETE FROM job_source_candidates WHERE id=?", (row['id'],))

            for row in conn.execute(
                """SELECT id,title,snippet FROM company_updates
                   WHERE update_type='opportunity'"""
            ).fetchall():
                if not title_lia_signal.search(row['title'] or ''):
                    conn.execute("DELETE FROM company_updates WHERE id=?", (row['id'],))
                    continue
                score, _, kind = evaluate(
                    row['title'], row['snippet'] or '', exclude_kw=excluded,
                    custom_keywords=custom,
                    security_description=security_role_text(row['snippet'] or ''),
                )
                if not score or kind != 'LIA / Praktik':
                    conn.execute("DELETE FROM company_updates WHERE id=?", (row['id'],))

            conn.execute(
                "INSERT INTO settings (key,value) VALUES ('lia_only_strict_import_cleanup_v1','1')"
            )

        # Remove retired career-level terms from legacy search settings so an
        # old preference list cannot keep triggering entry-level searches.
        keyword_cleanup = conn.execute(
            "SELECT 1 FROM settings WHERE key='lia_only_keyword_cleanup_v1'"
        ).fetchone()
        if not keyword_cleanup:
            retired_terms = {
                "junior", "trainee", "graduate", "entry-level", "entry level",
                "early career", "practicum",
            }
            for key in ("keywords_roll", "keywords_custom_lia"):
                row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
                if row:
                    kept = [line.strip() for line in row['value'].splitlines()
                            if line.strip().casefold() not in retired_terms]
                    conn.execute("UPDATE settings SET value=? WHERE key=?", ("\n".join(kept), key))
            conn.execute(
                "INSERT INTO settings (key,value) VALUES ('lia_only_keyword_cleanup_v1','1')"
            )

        # Remove the two ordinary vacancies the user identified, even if a
        # previous version/user action stored them under the LIA type.
        for table, url_column in (
            ("opportunities", "url"),
            ("job_source_candidates", "source_url"),
            ("company_updates", "source_url"),
        ):
            for ad_id in ("31859058", "31875102", "31841608"):
                conn.execute(
                    f"DELETE FROM {table} WHERE {url_column} LIKE ?",
                    (f"%/{ad_id}%",),
                )

        seeded = conn.execute(
            "SELECT 1 FROM settings WHERE key='job_page_sources_seeded_v1'"
        ).fetchone()
        if not seeded:
            for name, url, source_kind, auto_import in DEFAULT_JOB_PAGE_SOURCES:
                conn.execute(
                    """INSERT OR IGNORE INTO job_page_sources
                       (name, url, source_kind, auto_import, is_builtin)
                       VALUES (?, ?, ?, ?, 1)""",
                    (name, url, source_kind, auto_import),
                )
            conn.execute(
                "INSERT OR IGNORE INTO settings (key, value) VALUES ('job_page_sources_seeded_v1', '1')"
            )
        auto_import_migrated = conn.execute(
            "SELECT 1 FROM settings WHERE key='atea_auto_import_authorized_v1'"
        ).fetchone()
        if not auto_import_migrated:
            conn.execute(
                """UPDATE job_page_sources SET source_kind='detail', auto_import=1,
                   updated_at=datetime('now') WHERE url=?""",
                (DEFAULT_JOB_PAGE_SOURCES[0][1],),
            )
            conn.execute(
                "INSERT OR IGNORE INTO settings (key, value) VALUES ('atea_auto_import_authorized_v1', '1')"
            )
        atea_source_activated = conn.execute(
            "SELECT 1 FROM settings WHERE key='atea_direct_import_config_v2'"
        ).fetchone()
        if not atea_source_activated:
            name, url, source_kind, auto_import = DEFAULT_JOB_PAGE_SOURCES[0]
            conn.execute(
                """INSERT OR IGNORE INTO job_page_sources
                   (name, url, source_kind, auto_import, is_builtin)
                   VALUES (?, ?, ?, ?, 1)""",
                (name, url, source_kind, auto_import),
            )
            conn.execute(
                """UPDATE job_page_sources SET source_kind='detail', auto_import=1, active=1,
                   updated_at=datetime('now') WHERE url=?""",
                (url,),
            )
            conn.execute(
                "INSERT OR IGNORE INTO settings (key, value) VALUES ('atea_direct_import_config_v2', '1')"
            )
        opportunity_seeded = conn.execute(
            "SELECT 1 FROM settings WHERE key='atea_opportunity_seeded_v1'"
        ).fetchone()
        if not opportunity_seeded:
            _, url, _, _ = DEFAULT_JOB_PAGE_SOURCES[0]
            title = (
                "Spontanansökan för LIA - Region Mitt | Atea Eskilstuna, Kalmar, Karlskrona, "
                "Karlstad, Jönköping, Linköping, Norrköping, Nyköping, Skara, Västerås, Växjö, Örebro"
            )
            company = "Atea"
            content_hash = hashlib.sha256(
                f"{title.strip().lower()}|{url.strip().lower()}".encode("utf-8")
            ).hexdigest()
            exists = conn.execute(
                "SELECT id FROM opportunities WHERE url=? AND opportunity_type='LIA / Praktik' LIMIT 1",
                (url,),
            ).fetchone()
            if not exists:
                conn.execute(
                    """INSERT OR IGNORE INTO opportunities
                       (title, company, url, source, description, location, category,
                        opportunity_type, relevance_score, content_hash)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        title, company, url,
                        "Karriärsida: Atea — Spontanansökan för LIA - Region Mitt",
                        "Praktik/LIA. Atea Region Mitt tar emot spontanansökningar från LIA-studenter. "
                        "Områden omfattar bland annat server/virtualisering, nätverk, AI, analytics, "
                        "säkerhet, drift/IT-support, projektledning och försäljning. Ingen garanterad "
                        "LIA-plats; sista ansökan 2027-05-28.",
                        "Eskilstuna, Kalmar, Karlskrona, Karlstad, Jönköping, Linköping, "
                        "Norrköping, Nyköping, Skara, Västerås, Växjö, Örebro",
                        "Övrig IT-säkerhet", "LIA / Praktik", 84, content_hash,
                    ),
                )
            conn.execute(
                "UPDATE job_source_candidates SET status='reviewed' WHERE source_url=? AND status='new'",
                (url,),
            )
            conn.execute(
                "INSERT OR IGNORE INTO settings (key, value) VALUES ('atea_opportunity_seeded_v1', '1')"
            )
        manual_lia_sources_seeded = conn.execute(
            "SELECT 1 FROM settings WHERE key='manual_lia_page_sources_seeded_v1'"
        ).fetchone()
        if not manual_lia_sources_seeded:
            for name, url, source_kind, auto_import, active, note in MANUAL_LIA_PAGE_SOURCES:
                conn.execute(
                    """INSERT OR IGNORE INTO job_page_sources
                       (name,url,source_kind,auto_import,active,last_result,is_builtin)
                       VALUES (?,?,?,?,?,?,0)""",
                    (name,url,source_kind,auto_import,active,note),
                )
            conn.execute(
                "INSERT OR IGNORE INTO settings (key, value) VALUES ('manual_lia_page_sources_seeded_v1','1')"
            )
        # The user explicitly asked these two hub pages to appear in Sök LIA
        # even when the crawler cannot extract a specific vacancy. Save them as
        # clearly labelled page references, not as verified job openings.
        for title, company, url, description in MANUAL_LIA_PAGE_REFERENCES:
            content_hash = hashlib.sha256(
                f"{title.strip().lower()}|{url.strip().lower()}".encode("utf-8")
            ).hexdigest()
            exists = conn.execute(
                "SELECT 1 FROM opportunities WHERE url=? AND opportunity_type='LIA / Praktik' LIMIT 1",
                (url,),
            ).fetchone()
            if not exists:
                conn.execute(
                    """INSERT OR IGNORE INTO opportunities
                       (title, company, url, source, description, location, category,
                        opportunity_type, relevance_score, content_hash)
                       VALUES (?, ?, ?, ?, ?, '', ?, ?, ?, ?)""",
                    (title, company, url, f"Manuell sidreferens: {company}", description,
                     "Övrig IT-säkerhet", "LIA / Praktik", 70, content_hash),
                )
        detectify_removed = conn.execute(
            "SELECT 1 FROM settings WHERE key='detectify_manual_source_removed_v1'"
        ).fetchone()
        if not detectify_removed:
            conn.execute(
                "DELETE FROM job_page_sources WHERE url=?",
                ("https://careers.detectify.com/jobs/8500343-security-research-lia-internship-unpaid",),
            )
            conn.execute(
                "INSERT OR IGNORE INTO settings (key,value) VALUES ('detectify_manual_source_removed_v1','1')"
            )
        conn.commit()
