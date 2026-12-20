"""Shared URL normalization and content hashing for opportunity deduplication."""
from hashlib import sha256
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


_TRACKING_QUERY_KEYS = {"fbclid", "gclid", "mc_cid", "mc_eid", "ref", "source"}


def canonicalize_url(value: str | None) -> str:
    """Normalize common URL variants without removing meaningful query values."""
    raw = (value or "").strip()
    if not raw:
        return ""
    try:
        parts = urlsplit(raw)
        if not parts.scheme or not parts.netloc:
            return raw.rstrip("/").casefold()
        scheme = parts.scheme.casefold()
        hostname = (parts.hostname or "").casefold()
        if not hostname:
            return raw.rstrip("/").casefold()
        try:
            port = parts.port
        except ValueError:
            return raw.rstrip("/").casefold()
        if port and not ((scheme == "https" and port == 443) or (scheme == "http" and port == 80)):
            host = f"{hostname}:{port}"
        else:
            host = hostname
        if parts.username or parts.password:
            auth = parts.username or ""
            if parts.password:
                auth += ":" + parts.password
            host = auth + "@" + host
        path = parts.path or "/"
        if path != "/":
            path = path.rstrip("/")
        query_items = [
            (key, val) for key, val in parse_qsl(parts.query, keep_blank_values=True)
            if not key.casefold().startswith("utm_") and key.casefold() not in _TRACKING_QUERY_KEYS
        ]
        query_items.sort(key=lambda item: (item[0].casefold(), item[1]))
        return urlunsplit((scheme, host, path, urlencode(query_items, doseq=True), ""))
    except (TypeError, ValueError):
        return raw.rstrip("/").casefold()


def content_hash(title: str, company: str = "", url: str = "") -> str:
    normalized_url = canonicalize_url(url)
    if normalized_url:
        raw = f"{(title or '').strip().casefold()}|{normalized_url}"
    else:
        raw = f"{(title or '').strip().casefold()}|{(company or '').strip().casefold()}"
    return sha256(raw.encode("utf-8")).hexdigest()
