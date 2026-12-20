"""Försiktig, lokal regelbaserad analys av inklistrade företagstexter.

Funktionen lagrar ingenting och använder inga externa tjänster. Den returnerar
endast fält med tydliga etiketter eller ordagranna kategorisignaler; resten
lämnas tomt för användarens granskning.
"""
from datetime import date, datetime
import re
import unicodedata
from urllib.parse import urlsplit

CATEGORIES = ["Blue Team", "Red Team", "Övrig IT-säkerhet"]
OPPORTUNITY_TYPES = ["LIA / Praktik"]
STATUSES = [
    "active_opportunity",
    "ended_opportunity",
    "historical_signal",
    "potential_employer",
]

_LABELS = {
    "company_name": r"företagsnamn|arbetsgivare|företag|organisation|company",
    "website": r"företagswebbplats|företagswebb|webbplats|webbsida|website|company website",
    "location": r"plats|ort|kommun|location|city",
    "county": r"län|county",
    "title": r"titel|roll|position|tjänst|annonsrubrik|title|job title",
    "published_date": r"publicerad|publiceringsdatum|annonsdatum|published|posted date",
    "deadline_date": r"sista ansökningsdag|ansök senast|deadline|application deadline",
    "start_date": r"startdatum|start date|startar",
    "end_date": r"slutdatum|end date|anställning till",
    "contact": r"kontakt|contact",
    "summary": r"sammanfattning|kort beskrivning|summary",
    "notes": r"anteckning|notes",
}

_SWEDISH_MONTHS = {
    "januari": 1, "jan": 1, "februari": 2, "feb": 2,
    "mars": 3, "mar": 3, "april": 4, "apr": 4,
    "maj": 5, "juni": 6, "jun": 6, "juli": 7, "jul": 7,
    "augusti": 8, "aug": 8, "september": 9, "sep": 9,
    "oktober": 10, "okt": 10, "november": 11, "nov": 11,
    "december": 12, "dec": 12,
}


def normalize_company_name(value: str | None) -> str:
    """Normalize whitespace/case for exact-match review, not fuzzy merging."""
    value = unicodedata.normalize("NFKC", value or "").casefold()
    value = re.sub(r"\s+", " ", value).strip()
    return value.rstrip(" .,:;-")


def normalize_website(value: str | None) -> str | None:
    """Return a host/path key for an HTTP(S) URL, or None if invalid/empty."""
    value = (value or "").strip()
    if not value:
        return None
    candidate = value if re.match(r"^https?://", value, re.I) else f"https://{value}"
    try:
        parsed = urlsplit(candidate)
        host = (parsed.hostname or "").lower().removeprefix("www.")
        if not host or parsed.scheme.lower() not in {"http", "https"}:
            return None
        path = re.sub(r"/+", "/", parsed.path or "").rstrip("/").lower()
        return host + path
    except ValueError:
        return None


def _labelled_values(text: str) -> dict[str, str]:
    found = {}
    for key, labels in _LABELS.items():
        pattern = re.compile(rf"^\s*(?:{labels})\s*[:：\-–]\s*(.*?)\s*$", re.I)
        for line in text.splitlines():
            match = pattern.match(line)
            if match and match.group(1).strip():
                found[key] = match.group(1).strip()
                break
    return found


def _parse_date(value: str | None) -> str:
    if not value:
        return ""
    candidate = value.strip()
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%d/%m/%Y", "%d.%m.%Y"):
        try:
            return datetime.strptime(candidate, fmt).date().isoformat()
        except ValueError:
            pass
    match = re.fullmatch(r"(\d{1,2})\s+([A-Za-zÅÄÖåäö]+)\s+(\d{4})", candidate)
    if match:
        month = _SWEDISH_MONTHS.get(match.group(2).casefold())
        if month:
            try:
                return date(int(match.group(3)), month, int(match.group(1))).isoformat()
            except ValueError:
                return ""
    return ""


def _category_suggestions(text: str) -> list[str]:
    tests = {
        "Blue Team": r"\b(?:blue\s*team|soc|siem|incident response|incidenthantering|threat hunting|security operations)\b(?!\s*2\b)",
        "Red Team": r"\b(?:red\s*team|penetration testing|pentest(?:er|ing)?|ethical hacking|vulnerability assessment|sårbarhetstestning)\b",
        "Övrig IT-säkerhet": r"\b(?:cloud security|molnsäkerhet|network security|nätverkssäkerhet|informationssäkerhet|information security|it-säkerhet|cybersäkerhet)\b",
    }
    return [name for name, pattern in tests.items() if re.search(pattern, text, re.I)]


def _opportunity_type(text: str) -> str:
    return "LIA / Praktik" if re.search(r"\b(?:lia|praktik|internship|intern)\b", text, re.I) else ""


def _status_suggestion(text: str) -> str:
    if re.search(r"\b(?:tillsatt|annonsen är stängd|rollen är tillsatt|ansökan har stängt)\b", text, re.I):
        return "ended_opportunity"
    if re.search(r"\b(?:potentiell arbetsgivare|möjlig framtida arbetsgivare)\b", text, re.I):
        return "potential_employer"
    # Never infer that an ad is currently open from pasted text or its dates.
    return "historical_signal"


def analyze_pasted_text(text: str) -> dict:
    """Extract cautious, editable suggestions from text, without persisting it."""
    labelled = _labelled_values(text or "")
    result = {key: "" for key in _LABELS}
    for key in result:
        value = labelled.get(key, "")
        if key in {"published_date", "deadline_date", "start_date", "end_date"}:
            value = _parse_date(value)
        elif key in {"summary", "notes"}:
            value = value[:600 if key == "summary" else 1200]
        else:
            value = value[:300]
        result[key] = value

    result["categories"] = _category_suggestions(text or "")
    result["opportunity_type"] = _opportunity_type(text or "")
    result["status"] = _status_suggestion(text or "")
    # Do not treat a pasted source link or arbitrary URL as a company website.
    if result["website"] and not normalize_website(result["website"]):
        result["website"] = ""
    return result
