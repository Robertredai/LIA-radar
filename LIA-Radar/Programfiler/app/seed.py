"""No demo opportunities are inserted: the database contains only real imports and user entries."""
from app.db import get_connection


def seed_if_empty() -> None:
    """Intentionally do not seed sample or fictional opportunity data."""
    return None


def refresh_seed_examples() -> None:
    """Remove fictional samples left by older releases exactly once."""
    with get_connection() as conn:
        conn.execute("DELETE FROM opportunities WHERE is_seed = 1")
        conn.execute(
            "INSERT OR REPLACE INTO settings (key, value) VALUES ('seed_scope_version', '4')"
        )
        conn.commit()
