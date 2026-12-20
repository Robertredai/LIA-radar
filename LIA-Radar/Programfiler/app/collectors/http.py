"""Delade HTTP-hjälpare för insamlingen.

- Tydlig User-Agent som identifierar verktyget.
- robots.txt-kontroll för sid-hämtningar (t.ex. karriärsidor i steg 4).
  RSS-flöden hämtas enligt flödets egna villkor för personligt bruk
  (anges i flödet av Google News/Bing News) – flöden är avsedda för
  just feed-läsare och omfattas inte av robots.txt för crawlers.
- Återförsök med väntetid vid rate-limit (429) och serverfel (5xx).
"""
import time
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

import requests

USER_AGENT = "LIA-Radar/1.0 (personal local tool; Python requests)"
TIMEOUT = 20
MAX_RETRIES = 3

_robots_cache: dict = {}


def robots_allowed(url: str) -> bool:
    """Kontrollera robots.txt för en URL.

    Fail-open vid 404/nätverksfel: ingen robots.txt betyder inga
    begränsningar (RFC 9309).
    """
    parsed = urlparse(url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    if origin not in _robots_cache:
        parser = RobotFileParser()
        parser.set_url(origin + "/robots.txt")
        try:
            parser.read()
        except Exception:
            parser = None
        _robots_cache[origin] = parser
    parser = _robots_cache[origin]
    if parser is None:
        return True
    return parser.can_fetch(USER_AGENT, url)


def _get_with_retry(url: str, headers: dict, params: dict | None = None):
    """GET med återförsök vid 429/5xx (exponentiell väntetid)."""
    delay = 2
    last_exc = None
    for attempt in range(MAX_RETRIES + 1):
        try:
            resp = requests.get(url, headers=headers, params=params, timeout=TIMEOUT)
            if resp.status_code == 429 or resp.status_code >= 500:
                resp.raise_for_status()
            return resp
        except requests.HTTPError as exc:
            last_exc = exc
            status = exc.response.status_code if exc.response is not None else None
            if status == 429 or (status is not None and status >= 500):
                if attempt < MAX_RETRIES:
                    time.sleep(delay)
                    delay *= 2
                    continue
            raise
        except requests.RequestException as exc:
            last_exc = exc
            if attempt < MAX_RETRIES:
                time.sleep(delay)
                delay *= 2
                continue
            raise
    raise last_exc  # pragma: no cover


def fetch_text(url: str) -> str:
    resp = _get_with_retry(url, headers={"User-Agent": USER_AGENT})
    resp.raise_for_status()
    return resp.text


def fetch_json(url: str, params: dict | None = None, headers: dict | None = None) -> dict:
    request_headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    request_headers.update(headers or {})
    resp = _get_with_retry(
        url,
        headers=request_headers,
        params=params,
    )
    resp.raise_for_status()
    return resp.json()
