"""Startpunkt för LIA Radar.

Kör lokalt:
    python run.py

Miljövariabler (valfria):
    HOST=127.0.0.1   (standard – bara denna dator)
    PORT=5000
    DEBUG=0          (standard – debug ska normalt vara avstängt)
    LIA_RADAR_SECRET_KEY   (valfri; stabil nyckel för lokala sessioner)
"""
import ipaddress
import os

from app import create_app

app = create_app()

if __name__ == "__main__":
    host = os.environ.get("HOST", "127.0.0.1").strip().lower()
    port = int(os.environ.get("PORT", "5000"))
    allowed_bind_hosts = {"localhost", "127.0.0.1", "::1"}
    if host not in allowed_bind_hosts:
        try:
            parsed_host = ipaddress.ip_address(host)
        except ValueError:
            parsed_host = None
        if parsed_host is None or not parsed_host.is_loopback:
            raise SystemExit("Säkerhetsstopp: LIA Radar får bara bindas till loopback (127.0.0.1/localhost).")
    if os.environ.get("DEBUG", "0").strip() not in {"", "0", "false", "False"}:
        raise SystemExit("Säkerhetsstopp: DEBUG får inte aktiveras i den lokala appstarten.")
    from app.collectors.runner import start_daily_startup_search
    if start_daily_startup_search():
        print("Dagens sökning och kostnadsfria karriärsidscanning startar i bakgrunden.")
    print(f"LIA Radar startar på http://{host}:{port}")
    app.run(host=host, port=port, debug=False)
