"""Arbetsförmedlingens JobTech API (Platsbanken), officiellt och utan nyckel."""
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime
import re

from app.collectors.http import fetch_json
from app.collectors.keywords import evaluate, get_custom_keywords, get_exclude_keywords

API_URL = "https://jobsearch.api.jobtechdev.se/search"
# Korta parvisa sökfrågor ger bättre täckning än långa fraser som kräver att
# flera specialistord råkar finnas i samma annons. Alla träffar går igenom
# det separata, strikta relevansfiltret i keywords.py.
QUERIES = [
    "LIA SOC",
    "praktik SIEM",
    "LIA incident response",
    "LIA penetration testing",
    "praktik ethical hacking",
    "LIA network security",
    "praktik cloud security",
    "LIA informationssäkerhet",
    "praktik IT-säkerhetsanalys",
    "LIA cybersäkerhet",
    "praktik IT-säkerhet",
    "praktik digital forensics",
]
# The official API accepts up to 100 results per query (offset max 2000).
# A wider first page helps avoid dropping relevant ads outside the old top 20.
LIMIT = 100
# JobTech taxonomy group from the official ad record for IT-security specialist
# roles. This catches ads whose headline is poorly tokenized by free-text search.
OCCUPATION_GROUP_QUERIES = {
    "IT-säkerhetsspecialister": "BAeH_eg8_T2d",
}

_EMPLOYER_SECTION_HEADINGS = re.compile(
    r"^(?:om arbetsgivaren|om företaget|om verksamheten|om bolaget|om oss|om kunden|"
    r"om vår kund|om uppdragsgivaren|om kundföretaget|about (?:the )?employer|"
    r"about (?:the )?company|about (?:the )?customer|about (?:the )?client|"
    r"our client|the customer|the client|about us)\s*:?\s*$",
    re.IGNORECASE,
)
_OPTIONAL_SECTION_HEADINGS = re.compile(
    r"^(?:meriterande|önskvärt|önskade kvalifikationer|det är meriterande|"
    r"preferred qualifications|preferred skills|nice to have|bonus points)\s*:?\s*$",
    re.IGNORECASE,
)
_ROLE_SECTION_HEADINGS = re.compile(
    r"^(?:om rollen|arbetsuppgifter|dina arbetsuppgifter|exempel på arbetsuppgifter|"
    r"kvalifikationer|skallkrav|krav|vi söker|om dig|din profil|vem är du\??|är det här du\??|"
    r"din bakgrund|vad du kommer göra|vad du gör|what you will do|what you bring|"
    r"your profile|requirements|qualifications|experience|key responsibilities)\s*:?\s*$",
    re.IGNORECASE,
)
_DUTY_SECTION_HEADINGS = re.compile(
    r"^(?:om rollen|om tjänsten|arbetsuppgifter|dina arbetsuppgifter|exempel på arbetsuppgifter|"
    r"dina ansvarsområden|ansvarsområden|din roll|the role|about (?:the )?role|"
    r"your role|responsibilities|key responsibilities|what you will do|what you will be doing)\s*:?\s*$",
    re.IGNORECASE,
)
_NON_DUTY_SECTION_HEADINGS = re.compile(
    r"^(?:kvalifikationer|skallkrav|krav|om dig|din profil|vem är du\??|är det här du\??|"
    r"din bakgrund|requirements|qualifications|experience|your profile|what you bring|"
    r"who you are|your background|your skills|education|it's a plus if you have|"
    r"it is a plus if you have|meriterande(?: kunskaper)?|vi söker(?: dig som har)?|"
    r"teknik\s*&\s*verktyg|teknik och verktyg|verktyg(?: och teknik)?|"
    r"kompetens(?:områden)?|skills and tools|technology(?: and tools)?)\s*:?\s*$",
    re.IGNORECASE,
)


def role_match_text(description: str) -> str:
    """Ignore clearly labeled employer-about sections during relevance scoring.

    Keep the original description for the user; this shorter text is only used
    to prevent company boilerplate from making an unrelated opening look like
    a cybersecurity role.
    """
    kept = []
    in_ignored_section = False
    for line in (description or "").splitlines():
        clean = " ".join(line.split()).strip()
        # JobTech descriptions can preserve Markdown heading markers. Normalize
        # those only for section detection, keeping the source text otherwise.
        heading = clean.strip("*#:_- \t")
        if (_EMPLOYER_SECTION_HEADINGS.fullmatch(heading)
                or _OPTIONAL_SECTION_HEADINGS.fullmatch(heading)):
            in_ignored_section = True
            continue
        if in_ignored_section and _ROLE_SECTION_HEADINGS.fullmatch(heading):
            in_ignored_section = False
        if not in_ignored_section:
            kept.append(clean)
    return "\n".join(line for line in kept if line)


def security_role_text(description: str) -> str:
    """Return role summary/duties, excluding skill and qualification sections.

    This is separate from the full match text: career-level clues can live in
    requirements, while an incidental security skill should not make a generic
    engineering role look like an IT-security job.
    """
    text = role_match_text(description)
    lines = text.splitlines()
    has_section_markers = any(
        _DUTY_SECTION_HEADINGS.fullmatch(line.strip("*#:_- \t"))
        or _NON_DUTY_SECTION_HEADINGS.fullmatch(line.strip("*#:_- \t"))
        for line in lines
    )
    if not has_section_markers:
        return text

    kept = []
    in_duties = True  # Keep an opening role summary until a profile/requirements heading.
    for line in lines:
        heading = line.strip("*#:_- \t")
        if _DUTY_SECTION_HEADINGS.fullmatch(heading):
            in_duties = True
            continue
        if (_NON_DUTY_SECTION_HEADINGS.fullmatch(heading)
                or _EMPLOYER_SECTION_HEADINGS.fullmatch(heading)
                or _OPTIONAL_SECTION_HEADINGS.fullmatch(heading)):
            in_duties = False
            continue
        if in_duties:
            kept.append(line)
    return "\n".join(kept)


def _api_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).date()
    except (TypeError, ValueError):
        try:
            return date.fromisoformat(str(value)[:10])
        except (TypeError, ValueError):
            return None


def is_current_ad(hit: dict, *, today: date | None = None) -> bool:
    """Reject explicitly removed, not-yet-published, and expired JobTech ads."""
    today = today or date.today()
    removed = hit.get("removed")
    if removed is True or str(removed).strip().lower() in {"true", "1", "yes"}:
        return False
    publication_date = _api_date(hit.get("publication_date"))
    if publication_date and publication_date > today:
        return False
    closing_date = _api_date(hit.get("application_deadline"))
    if closing_date is None:
        closing_date = _api_date(hit.get("last_publication_date"))
    if closing_date and closing_date < today:
        return False
    return True


def queries_for_custom_terms(custom_keywords: dict[str, list[str]]) -> list[str]:
    """Add bounded literal user terms as extra JobTech queries."""
    builtins = [query.casefold() for query in QUERIES]
    custom = []
    seen = set()
    for terms in custom_keywords.values():
        for term in terms:
            key = term.casefold().strip()
            if key and not any(key in query for query in builtins) and key not in seen:
                seen.add(key)
                custom.append(term.strip())
    return QUERIES + custom[:20]


QUERY_WORKERS = 4


def collect_with_errors(*, today: date | None = None) -> tuple[list[dict], list[str]]:
    """Fetch targeted queries concurrently, preserving deterministic result order."""
    today = today or date.today()
    custom_keywords = get_custom_keywords()
    exclude_keywords = get_exclude_keywords()
    queries = queries_for_custom_terms(custom_keywords)
    search_specs = [
        (f"text: {query}", {"q": query, "limit": LIMIT})
        for query in queries
    ]
    # Taxonomy search is an independent route to relevant ads when free-text
    # tokenization/ranking misses a compound Swedish job title.
    search_specs.extend(
        (f"occupation group: {label}", {"occupation-group": concept_id,
                                         "limit": LIMIT, "sort": "pubdate-desc"})
        for label, concept_id in OCCUPATION_GROUP_QUERIES.items()
    )
    responses: list[dict | None] = [None] * len(search_specs)
    errors: list[str] = []
    with ThreadPoolExecutor(max_workers=QUERY_WORKERS, thread_name_prefix="jobtech") as pool:
        pending = {
            pool.submit(
                fetch_json,
                API_URL,
                params=params,
                headers={"x-feature-enable-false-negative": "true"},
            ): (index, label)
            for index, (label, params) in enumerate(search_specs)
        }
        for future in as_completed(pending):
            index, label = pending[future]
            try:
                responses[index] = future.result()
            except Exception as exc:
                errors.append(f"{label}: {exc.__class__.__name__}")

    # The taxonomy endpoint can return more than one page (the current
    # IT-security group commonly exceeds the 100-hit API page size). Fetch the
    # remaining pages so older-but-still-open ads aren't silently dropped.
    for index, (label, params) in enumerate(search_specs):
        if "occupation-group" not in params or responses[index] is None:
            continue
        total = responses[index].get("total", 0)
        if isinstance(total, dict):
            total = total.get("value", 0)
        try:
            total = int(total)
        except (TypeError, ValueError):
            total = len(responses[index].get("hits", []))
        # JobTech documents a maximum offset of 2000. Start after page one;
        # never exceed that documented ceiling.
        for offset in range(LIMIT, min(total, 2000 + LIMIT), LIMIT):
            page_params = {**params, "offset": offset}
            try:
                page = fetch_json(
                    API_URL,
                    params=page_params,
                    headers={"x-feature-enable-false-negative": "true"},
                )
                responses[index].setdefault("hits", []).extend(page.get("hits", []))
            except Exception as exc:
                errors.append(f"{label} offset {offset}: {exc.__class__.__name__}")

    items = []
    seen_ids = set()
    for data in responses:
        if data is None:
            continue
        for hit in data.get("hits", []):
            ad_id = hit.get("id")
            if not ad_id or ad_id in seen_ids:
                continue
            seen_ids.add(ad_id)
            if not is_current_ad(hit, today=today):
                continue
            addr = hit.get("workplace_address") or {}
            location = addr.get("city") or addr.get("municipality") or ""
            description = (hit.get("description") or {}).get("text", "")
            title = hit.get("headline", "")
            match_description = role_match_text(description)
            security_description = security_role_text(description)
            score, _, opportunity_type = evaluate(
                title, match_description, exclude_kw=exclude_keywords,
                custom_keywords=custom_keywords,
                security_description=security_description,
            )
            if not score or opportunity_type != "LIA / Praktik":
                continue
            items.append({
                "title": title,
                "company": (hit.get("employer") or {}).get("name", ""),
                "url": hit.get("webpage_url") or f"https://arbetsformedlingen.se/platsbanken/annonser/{ad_id}",
                "description": description,
                "match_description": match_description,
                "security_description": security_description,
                "publication_date": hit.get("publication_date", ""),
                "application_deadline": hit.get("application_deadline") or hit.get("last_publication_date", ""),
                "location": location,
            })
    return items, errors


def collect(*, today: date | None = None) -> list[dict]:
    """Sök Platsbanken; retained as a simple-list compatibility wrapper."""
    items, errors = collect_with_errors(today=today)
    if not items and errors:
        raise RuntimeError(f"Alla JobTech-sökningar misslyckades ({len(errors)} av {len(queries_for_custom_terms(get_custom_keywords()))}).")
    return items
