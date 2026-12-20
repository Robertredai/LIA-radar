"""Databashantering för LIA Radar (SQLite, körs lokalt)."""
import sqlite3
from datetime import datetime
from pathlib import Path

from app.opportunity_utils import canonicalize_url

APP_DIR = Path(__file__).resolve().parent.parent
# In the clean download bundle, runtime files live in ``Programfiler`` while
# ``data/lia_radar.db`` stays beside that folder so launcher clutter is avoided
# without moving or overwriting an existing database. Development checkouts
# continue using their own project root as before.
BASE_DIR = APP_DIR.parent if APP_DIR.name.casefold() == "programfiler" else APP_DIR
DB_PATH = BASE_DIR / "data" / "lia_radar.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS opportunities (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    title           TEXT NOT NULL,
    company         TEXT,
    url             TEXT,
    source          TEXT NOT NULL DEFAULT 'Manuell',
    description     TEXT,
    notes           TEXT NOT NULL DEFAULT '',
    normalized_url  TEXT,
    published_at    TEXT,
    deadline_date   TEXT,
    deleted_at      TEXT,
    location        TEXT,
    category        TEXT,
    opportunity_type TEXT,
    relevance_score INTEGER NOT NULL DEFAULT 0,
    status          TEXT NOT NULL DEFAULT 'Ny',
    flagged         INTEGER NOT NULL DEFAULT 0,
    is_seed         INTEGER NOT NULL DEFAULT 0,
    content_hash    TEXT UNIQUE,
    created_at      TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_status   ON opportunities(status);
CREATE INDEX IF NOT EXISTS idx_category ON opportunities(category);
CREATE INDEX IF NOT EXISTS idx_created  ON opportunities(created_at);

CREATE TABLE IF NOT EXISTS feeds (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT NOT NULL,
    url        TEXT NOT NULL UNIQUE,
    active     INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    source      TEXT NOT NULL,
    started_at  TEXT NOT NULL DEFAULT (datetime('now')),
    finished_at TEXT,
    found       INTEGER NOT NULL DEFAULT 0,
    imported    INTEGER NOT NULL DEFAULT 0,
    skipped     INTEGER NOT NULL DEFAULT 0,
    error       TEXT
);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

# Additive schema: new company data is kept separate from job opportunities,
# so historical/company signals cannot accidentally appear as open vacancies.
COMPANY_SCHEMA = """
CREATE TABLE IF NOT EXISTS companies (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    name                TEXT NOT NULL,
    normalized_name     TEXT NOT NULL,
    website             TEXT,
    normalized_website  TEXT,
    location            TEXT,
    county              TEXT,
    street_address      TEXT,
    contact_name        TEXT,
    contact_role        TEXT,
    contact_email       TEXT,
    contact_phone       TEXT,
    latitude            REAL,
    longitude           REAL,
    coordinate_precision TEXT CHECK (
        coordinate_precision IS NULL OR coordinate_precision IN ('exact', 'approximate')
    ),
    coordinate_source   TEXT,
    notes               TEXT,
    created_at          TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at          TEXT NOT NULL DEFAULT (datetime('now')),
    CHECK ((latitude IS NULL AND longitude IS NULL) OR
           (latitude IS NOT NULL AND longitude IS NOT NULL AND
            latitude BETWEEN -90 AND 90 AND longitude BETWEEN -180 AND 180))
);
CREATE INDEX IF NOT EXISTS idx_companies_normalized_name
    ON companies(normalized_name);
CREATE INDEX IF NOT EXISTS idx_companies_normalized_website
    ON companies(normalized_website);
CREATE INDEX IF NOT EXISTS idx_companies_county ON companies(county);

CREATE TABLE IF NOT EXISTS company_discoveries (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id      INTEGER REFERENCES companies(id) ON DELETE SET NULL,
    title           TEXT,
    opportunity_type TEXT CHECK (
                        opportunity_type IS NULL OR
                        opportunity_type IN ('LIA / Praktik', 'Juniorjobb')
                    ),
    source_name     TEXT,
    source_url      TEXT,
    company_website TEXT,
    location        TEXT,
    county          TEXT,
    status          TEXT NOT NULL CHECK (status IN (
                        'active_opportunity', 'ended_opportunity',
                        'historical_signal', 'potential_employer'
                    )),
    published_date  TEXT,
    deadline_date   TEXT,
    start_date      TEXT,
    end_date        TEXT,
    contact         TEXT,
    summary         TEXT,
    notes           TEXT,
    created_at      TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_discoveries_company ON company_discoveries(company_id);
CREATE INDEX IF NOT EXISTS idx_discoveries_status ON company_discoveries(status);
CREATE INDEX IF NOT EXISTS idx_discoveries_published ON company_discoveries(published_date);

CREATE TABLE IF NOT EXISTS company_discovery_categories (
    discovery_id INTEGER NOT NULL
                 REFERENCES company_discoveries(id) ON DELETE CASCADE,
    category     TEXT NOT NULL CHECK (category IN (
                     'Blue Team', 'Red Team', 'Övrig IT-säkerhet'
                 )),
    PRIMARY KEY (discovery_id, category)
);
"""

MONITOR_SCHEMA = """
CREATE TABLE IF NOT EXISTS company_monitoring (
    company_id INTEGER PRIMARY KEY REFERENCES companies(id) ON DELETE CASCADE,
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    last_checked TEXT,
    last_search_at TEXT,
    last_error TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS company_updates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    update_type TEXT NOT NULL CHECK (update_type IN ('opportunity', 'event', 'news')),
    title TEXT NOT NULL,
    snippet TEXT,
    source_name TEXT NOT NULL,
    source_url TEXT NOT NULL,
    published_at TEXT,
    discovered_at TEXT NOT NULL DEFAULT (datetime('now')),
    status TEXT NOT NULL DEFAULT 'new' CHECK (status IN ('new', 'reviewed', 'dismissed')),
    provider TEXT NOT NULL,
    content_hash TEXT NOT NULL UNIQUE,
    notified_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_company_updates_company_created
    ON company_updates(company_id, discovered_at DESC);
CREATE INDEX IF NOT EXISTS idx_company_updates_status_created
    ON company_updates(status, discovered_at DESC);
CREATE TABLE IF NOT EXISTS company_monitor_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL DEFAULT (datetime('now')),
    finished_at TEXT,
    companies_checked INTEGER NOT NULL DEFAULT 0,
    feeds_checked INTEGER NOT NULL DEFAULT 0,
    results_found INTEGER NOT NULL DEFAULT 0,
    new_updates INTEGER NOT NULL DEFAULT 0,
    search_api_calls INTEGER NOT NULL DEFAULT 0,
    error TEXT
);
CREATE TABLE IF NOT EXISTS monitor_api_usage (
    month TEXT NOT NULL,
    provider TEXT NOT NULL,
    calls INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (month, provider)
);
CREATE TABLE IF NOT EXISTS company_reminders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    update_id INTEGER REFERENCES company_updates(id) ON DELETE SET NULL,
    title TEXT NOT NULL,
    due_date TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'done', 'cancelled')),
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    completed_at TEXT,
    notified_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_company_reminders_due
    ON company_reminders(status, due_date, notified_at);
CREATE TABLE IF NOT EXISTS opportunity_reminders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    opportunity_id INTEGER NOT NULL REFERENCES opportunities(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    due_date TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'done', 'cancelled')),
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    completed_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_opportunity_reminders_due
    ON opportunity_reminders(status, due_date, opportunity_id);
"""

JOB_SOURCE_SCHEMA = """
CREATE TABLE IF NOT EXISTS job_source_candidates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    company TEXT NOT NULL DEFAULT '',
    source_name TEXT NOT NULL,
    source_url TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    location TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL CHECK (category IN ('Blue Team', 'Red Team', 'Övrig IT-säkerhet')),
    opportunity_type TEXT NOT NULL CHECK (opportunity_type IN ('LIA / Praktik', 'Juniorjobb')),
    relevance_score INTEGER NOT NULL DEFAULT 0,
    content_hash TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL DEFAULT 'new' CHECK (status IN ('new', 'reviewed', 'dismissed')),
    discovered_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_job_source_candidates_status_created
    ON job_source_candidates(status, discovered_at DESC);
CREATE TABLE IF NOT EXISTS job_page_sources (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    url TEXT NOT NULL UNIQUE,
    source_kind TEXT NOT NULL DEFAULT 'listing' CHECK (source_kind IN ('listing', 'detail')),
    auto_import INTEGER NOT NULL DEFAULT 0 CHECK (auto_import IN (0, 1)),
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    is_builtin INTEGER NOT NULL DEFAULT 0 CHECK (is_builtin IN (0, 1)),
    last_checked TEXT,
    last_result TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_job_page_sources_active_name
    ON job_page_sources(active, name COLLATE NOCASE);
"""

MATERIAL_SCHEMA = """
CREATE TABLE IF NOT EXISTS material_imports (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    source_type     TEXT NOT NULL CHECK (source_type IN ('document', 'web_link', 'manual_link')),
    source_name     TEXT NOT NULL,
    source_url      TEXT,
    extracted_text  TEXT NOT NULL DEFAULT '',
    draft_json      TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'needs_review'
                    CHECK (status IN ('needs_review', 'saved', 'dismissed')),
    content_hash    TEXT NOT NULL UNIQUE,
    extraction_note TEXT,
    created_at      TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_material_imports_status_created
    ON material_imports(status, created_at);
"""


class _ClosingConnection(sqlite3.Connection):
    """Keep sqlite's commit/rollback context behavior and always close on exit."""

    def __exit__(self, exc_type, exc_value, traceback):
        try:
            return super().__exit__(exc_type, exc_value, traceback)
        finally:
            self.close()


def get_connection() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, factory=_ClosingConnection)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _backup_before_schema_migration() -> Path | None:
    """Back up an existing database before any additive schema migration.

    SQLite's backup API includes committed WAL content and writes a consistent
    snapshot. If the backup cannot be created and verified, startup stops
    rather than attempting the schema migration without a recovery point.
    """
    if not DB_PATH.exists() or DB_PATH.stat().st_size == 0:
        return None
    source = sqlite3.connect(DB_PATH)
    try:
        tables = {row[0] for row in source.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not tables:
            return None
        expected_tables = {
            "opportunities", "feeds", "runs", "settings", "companies",
            "company_discoveries", "company_discovery_categories", "company_monitoring",
            "company_updates", "company_monitor_runs", "monitor_api_usage",
            "company_reminders", "opportunity_reminders", "material_imports", "job_source_candidates", "job_page_sources",
        }
        needs_migration = not expected_tables.issubset(tables)
        required_columns = {
            "opportunities": {"is_seed", "opportunity_type", "company_id", "notes", "deleted_at", "normalized_url", "published_at", "deadline_date"},
            "company_monitoring": {"last_error"},
            "companies": {"street_address", "contact_name", "contact_role", "contact_email", "contact_phone"},
            "company_discoveries": {"title", "opportunity_type", "company_website", "location", "county"},
            "job_page_sources": {"source_kind", "auto_import"},
        }
        for table_name, required in required_columns.items():
            if table_name in tables:
                columns = {row[1] for row in source.execute(f"PRAGMA table_info({table_name})")}
                needs_migration |= not required.issubset(columns)
        if {"job_page_sources", "settings"}.issubset(tables):
            has_detectify_source = source.execute(
                "SELECT 1 FROM job_page_sources WHERE url=? LIMIT 1",
                ("https://careers.detectify.com/jobs/8500343-security-research-lia-internship-unpaid",),
            ).fetchone()
            has_cleanup_marker = source.execute(
                "SELECT 1 FROM settings WHERE key='detectify_manual_source_removed_v1'"
            ).fetchone()
            needs_migration |= bool(has_detectify_source and not has_cleanup_marker)
        if {"opportunities", "settings"}.issubset(tables):
            compact_marker = source.execute(
                "SELECT 1 FROM settings WHERE key='compact_opportunity_copy_v1'"
            ).fetchone()
            opportunity_cols = {row[1] for row in source.execute("PRAGMA table_info(opportunities)")}
            if not compact_marker and {"description", "opportunity_type"}.issubset(opportunity_cols):
                has_copy = source.execute(
                    """SELECT 1 FROM opportunities
                       WHERE opportunity_type IN ('LIA / Praktik','Juniorjobb')
                         AND COALESCE(description,'')<>'' LIMIT 1"""
                ).fetchone()
                needs_migration |= bool(has_copy)
        if not needs_migration:
            return None
        timestamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        backup_path = DB_PATH.with_name(f"{DB_PATH.stem}.pre-migration-{timestamp}.db")
        destination = sqlite3.connect(backup_path)
        try:
            source.backup(destination)
            result = destination.execute("PRAGMA integrity_check").fetchone()
            if not result or result[0] != "ok":
                raise RuntimeError("Pre-migration database backup failed integrity_check")
        finally:
            destination.close()
        return backup_path
    finally:
        source.close()


def init_db() -> None:
    """Skapa databasen och kör idempotenta, additiva migreringar.

    Befintliga opportunity-rader bevaras. Företagsprofiler och manuella
    upptäckter får egna tabeller; en valfri FK kopplar befintliga träffar
    till ett företag utan att flytta eller skriva om deras data.
    """
    _backup_before_schema_migration()
    with get_connection() as conn:
        conn.executescript(SCHEMA)
        cols = [r[1] for r in conn.execute("PRAGMA table_info(opportunities)").fetchall()]
        if "is_seed" not in cols:
            conn.execute(
                "ALTER TABLE opportunities ADD COLUMN is_seed INTEGER NOT NULL DEFAULT 0"
            )
        if "opportunity_type" not in cols:
            conn.execute("ALTER TABLE opportunities ADD COLUMN opportunity_type TEXT")

        # Create referenced table before adding the optional FK column.
        conn.executescript(COMPANY_SCHEMA)
        company_cols = {r[1] for r in conn.execute("PRAGMA table_info(companies)").fetchall()}
        for column in ("street_address", "contact_name", "contact_role", "contact_email", "contact_phone"):
            if column not in company_cols:
                conn.execute(f"ALTER TABLE companies ADD COLUMN {column} TEXT")
        conn.executescript(MATERIAL_SCHEMA)
        conn.executescript(MONITOR_SCHEMA)
        conn.executescript(JOB_SOURCE_SCHEMA)
        job_page_cols = {r[1] for r in conn.execute("PRAGMA table_info(job_page_sources)").fetchall()}
        if "source_kind" not in job_page_cols:
            conn.execute(
                "ALTER TABLE job_page_sources ADD COLUMN source_kind TEXT NOT NULL DEFAULT 'listing' "
                "CHECK (source_kind IN ('listing', 'detail'))"
            )
        if "auto_import" not in job_page_cols:
            conn.execute(
                "ALTER TABLE job_page_sources ADD COLUMN auto_import INTEGER NOT NULL DEFAULT 0 "
                "CHECK (auto_import IN (0, 1))"
            )
        discovery_cols = {
            r[1] for r in conn.execute("PRAGMA table_info(company_discoveries)").fetchall()
        }
        if "title" not in discovery_cols:
            conn.execute("ALTER TABLE company_discoveries ADD COLUMN title TEXT")
        if "opportunity_type" not in discovery_cols:
            conn.execute(
                "ALTER TABLE company_discoveries ADD COLUMN opportunity_type TEXT "
                "CHECK (opportunity_type IS NULL OR "
                "opportunity_type IN ('LIA / Praktik', 'Juniorjobb'))"
            )
        for column in ("company_website", "location", "county"):
            if column not in discovery_cols:
                conn.execute(f"ALTER TABLE company_discoveries ADD COLUMN {column} TEXT")

        cols = [r[1] for r in conn.execute("PRAGMA table_info(opportunities)").fetchall()]
        if "company_id" not in cols:
            conn.execute(
                "ALTER TABLE opportunities ADD COLUMN company_id INTEGER "
                "REFERENCES companies(id) ON DELETE SET NULL"
            )
        if "notes" not in cols:
            conn.execute("ALTER TABLE opportunities ADD COLUMN notes TEXT NOT NULL DEFAULT ''")
        if "deleted_at" not in cols:
            conn.execute("ALTER TABLE opportunities ADD COLUMN deleted_at TEXT")
        if "normalized_url" not in cols:
            conn.execute("ALTER TABLE opportunities ADD COLUMN normalized_url TEXT")
        if "published_at" not in cols:
            conn.execute("ALTER TABLE opportunities ADD COLUMN published_at TEXT")
        if "deadline_date" not in cols:
            conn.execute("ALTER TABLE opportunities ADD COLUMN deadline_date TEXT")
        monitor_cols = {r[1] for r in conn.execute("PRAGMA table_info(company_monitoring)").fetchall()}
        if "last_error" not in monitor_cols:
            conn.execute("ALTER TABLE company_monitoring ADD COLUMN last_error TEXT")
        for row in conn.execute("SELECT id,url FROM opportunities WHERE COALESCE(url,'')<>'' AND normalized_url IS NULL").fetchall():
            normalized = canonicalize_url(row["url"])
            if normalized:
                conn.execute("UPDATE opportunities SET normalized_url=? WHERE id=?", (normalized, row["id"]))
        conn.execute("CREATE INDEX IF NOT EXISTS idx_opportunities_normalized_url ON opportunities(normalized_url)")
        compact_copy_migrated = conn.execute(
            "SELECT 1 FROM settings WHERE key='compact_opportunity_copy_v1'"
        ).fetchone()
        if not compact_copy_migrated:
            conn.execute(
                """UPDATE opportunities SET description=''
                   WHERE opportunity_type IN ('LIA / Praktik','Juniorjobb')"""
            )
            conn.execute(
                "INSERT OR IGNORE INTO settings (key,value) VALUES ('compact_opportunity_copy_v1','1')"
            )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_opportunities_company "
            "ON opportunities(company_id)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_opportunities_deleted_type "
            "ON opportunities(deleted_at, opportunity_type)"
        )
        conn.commit()
