"""Scheduled entry point for Windows Task Scheduler; does not start Flask."""
import sys

from app.company_monitor import notify_local_alerts, run_company_monitor
from app.db import get_connection


def main() -> int:
    try:
        with get_connection() as conn:
            tables = {row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()}
        required = {"company_monitoring", "company_updates", "company_monitor_runs"}
        if not required.issubset(tables):
            print("Starta LIA Radar en gång först så att databasschemat uppdateras.")
            return 2
        result = run_company_monitor()
        toast_count = notify_local_alerts()
        print(
            "Bevakning klar: {companies_checked} företag, {new_updates} nya signaler, "
            "{search_api_calls} sök-API-anrop, {toast_count} Windows-notiser.".format(
                **result, toast_count=toast_count
            )
        )
        return 0
    except Exception as exc:
        # Avoid printing request URLs or API keys in error output.
        print(f"Bevakningen misslyckades ({exc.__class__.__name__}).")
        return 1


if __name__ == "__main__":
    sys.exit(main())
