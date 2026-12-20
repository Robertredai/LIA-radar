"""Read-only schema check for the optional Windows monitoring task installer."""
import sqlite3
import sys
from pathlib import Path

path = Path(__file__).resolve().parent / "data" / "lia_radar.db"
if not path.exists():
    print("Starta LIA Radar en gång först så att databasschemat skapas.")
    sys.exit(2)
conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
try:
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
finally:
    conn.close()
required = {"company_monitoring", "company_updates", "company_monitor_runs"}
if not required.issubset(tables):
    print("Bevakningstabeller saknas. Starta LIA Radar en gång och försök igen.")
    sys.exit(2)
print("Databasschemat är redo.")
