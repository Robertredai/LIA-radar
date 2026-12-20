"""Relevansfilter och kategorisering av LIA/praktik i tre områden."""
import re

from app.db import get_connection

AREAS = ("Blue Team", "Red Team", "Övrig IT-säkerhet")
AREA_CUSTOM_KEYS = {
    "Blue Team": "keywords_custom_blue",
    "Red Team": "keywords_custom_red",
    "Övrig IT-säkerhet": "keywords_custom_other",
}
BUILTIN_TERM_LABELS = {
    "Blue Team": ["SOC", "SIEM", "security operations", "incident response", "incidenthantering", "threat hunting"],
    "Red Team": ["penetration testing/pentest", "ethical hacking", "vulnerability assessment", "sårbarhetstestning", "security testing"],
    "Övrig IT-säkerhet": ["nätverkssäkerhet", "network security", "cloud security", "informationssäkerhet", "IT-säkerhetsanalys", "cybersäkerhet", "säkerhet nära IT-/nätverkstermer (kontextuell matchning)"],
    "LIA / praktik": ["LIA", "praktikplats", "praktikant", "internship"],
}
CUSTOM_SETTING_KEYS = {
    "blue": "keywords_custom_blue",
    "red": "keywords_custom_red",
    "other": "keywords_custom_other",
    "lia": "keywords_custom_lia",
}
AREA_PATTERNS = {
    "Blue Team": [
        r"\bsoc\b(?!\s*2)", r"\bblue[\s-]+team\b", r"\bsiem\b",
        r"\bsecurity operations\b", r"\bincident response\b",
        r"\bincidenthantering\b", r"\bincident responder\b",
        r"\bthreat hunting\b", r"\bthreat hunter\b",
        r"\bsoc[\s-]*(?:analyst|analytiker)\b",
    ],
    "Red Team": [
        r"\bred[\s-]+team\b", r"\bpenetration[\s-]*test(?:ing|er)?\b",
        r"\bpenetrationstest(?:ning)?\b", r"\bpentest(?:ing|er|ning)?\b", r"\bethical hacking\b",
        r"\bethical hacker\b", r"\bvulnerability assessment\b",
        r"\bvulnerability testing\b", r"\bsecurity testing\b",
        r"\bsecurity tester\b", r"\bsårbarhetstest(?:ning)?\b",
    ],
    "Övrig IT-säkerhet": [
        r"\bnätverkssäkerhet\b", r"\bnetwork security\b",
        r"\bcloud security\b", r"\bmolnsäkerhet\b",
        r"\binformationssäkerhet\b", r"\binformation security\b",
        r"\bit[\s-]*säkerhet\w*\b",
        r"\bit[\s-]+security analyst\b", r"\bit[\s-]+security analysis\b",
        r"\bit[\s-]+säkerhetsanalys(?:t|er)?\b", r"\bit[\s-]+säkerhetsanalytiker\b",
        r"\bsäkerhetsanalytiker\b", r"\bcybersecurity analyst\b", r"\binformation security analyst\b",
        r"\bsårbarhetshanter\w*\b", r"\bsäkerhetsgransk\w*\b",
        r"\bsäkerhetsanalys\w*\b", r"\bsäkerhetsincident\w*\b",
        r"\bsäkerhetshändelse\w*\b", r"\bbehörighets(?:styrning|hantering)\b",
        r"\båtkomstkontroll\w*\b",
        r"\bit security\b", r"\bit-säkerhet\b", r"\bcybersäkerhet\b",
        r"\bsecurity engineer\b", r"\bsäkerhetsingenjör\b",
        r"\bidentity and access management\b", r"\biam\b", r"\bpam\b",
        r"\bzero trust\b", r"\bendpoint security\b", r"\bedr\b", r"\bxdr\b",
        r"\bfirewall\b", r"\bbrandvägg(?:ar)?\b", r"\bpki\b",
        r"\bcryptograph(?:y|ic)\b", r"\bkryptering\b",
        r"\bvulnerability management\b", r"\bthreat intelligence\b",
        r"\bmalware analysis\b", r"\bdigital forensics\b",
    ],
}
# Headline cues may be short and direct. Description cues are deliberately
# narrower: a casual mention of "praktik" or the proper noun "Practicum" in
# company boilerplate must not turn an ordinary job into an internship.
LIA_TITLE_PATTERNS = [
    r"\blia\b", r"\bpraktik\w*\b", r"\binternship\b",
]
LIA_DESCRIPTION_PATTERNS = [
    r"\blia[\s/-]*(?:student\w*|plats\w*|period\w*|praktik\w*|ansök\w*|termin\w*|program\w*)\b",
    r"\bpraktikplats(?:en|er)?\b", r"\bpraktikant(?:en|er)?\b",
    r"\bpraktikperiod(?:en|er)?\b", r"\bpraktiktermin(?:en)?\b",
    r"\bpraktikprogram\w*\b", r"\binternship\b",
    r"\bintern\s+(?:role|position|placement|program|programme)\b",
    r"\bwork placement\b", r"\bpractical placement\b",
]


def has_lia_title_signal(title: str) -> bool:
    """True only when the headline itself identifies LIA/practice/internship."""
    return _has_pattern(title or "", LIA_TITLE_PATTERNS)
TITLE_SECURITY_PATTERNS = [
    r"\bsecurity\b", r"\bsäkerhet\b", r"\bcyber\w*\b",
    # Swedish compounds such as IT-säkerhetsspecialist have no word boundary
    # after "säkerhet"; match the IT-security stem plus its compound suffix.
    r"\bit[\s-]*säkerhet\w*\b",
    r"\bsoc\b(?!\s*2)", r"\bsiem\b", r"\bblue[\s-]+team\b",
    r"\bred[\s-]+team\b", r"\bpenetration\b", r"\bpentest(?:er|ing)?\b",
    r"\bethical hacker\b", r"\bvulnerability\b", r"\bthreat\b",
    r"\bincident response\b", r"\bincidenthantering\b",
    r"\bnetwork security\b", r"\bnätverkssäkerhet\b",
    r"\bcloud security\b", r"\bmolnsäkerhet\b",
    r"\binformation security\b", r"\binformationssäkerhet\b",
    r"\binfosec\b", r"\bsecurity engineer\b", r"\bsäkerhetsingenjör\b",
    r"\bidentity and access management\b", r"\biam\b", r"\bpam\b",
    r"\bzero trust\b", r"\bendpoint security\b", r"\bedr\b", r"\bxdr\b",
    r"\bfirewall\b", r"\bbrandvägg(?:ar)?\b", r"\bpki\b",
    r"\bcryptograph(?:y|ic)\b", r"\bkryptering\b",
    r"\bvulnerability management\b", r"\bthreat intelligence\b",
    r"\bmalware analysis\b", r"\bdigital forensics\b",
]
GENERIC_SECURITY_PATTERN = r"\b(?:security|säkerhet)\b"
# Broad ICT terms may disambiguate a generic "security" label only when they
# appear close to it; distant employer boilerplate must not classify a role.
LOCAL_ICT_CONTEXT_PATTERN = re.compile(
    r"\b(?:it|nätverk|network|server|virtualisering|cloud|moln|siem|soc|"
    r"cyber\w*|digital(?:isering)?|it[ -]?support)\b",
    re.IGNORECASE,
)
DEFAULT_EXCLUDE_KEYWORDS = [
    "senior", "chef", "manager", "ledare", "gruppchef", "head of",
    "director", "enhetschef", "teamledare", "lead", "principal",
]
NON_TARGET_ROLE_PATTERNS = [
    r"\bhr\b", r"\bhuman resources\b", r"\brecruit(?:er|ment)\b",
    r"\bsales\b", r"\baccount executive\b", r"\bmarketing\b",
    r"\bfinance\b", r"\baccountant\b", r"\bcustomer service\b",
    r"\breceptionist\b", r"\bpayroll\b",
    r"\bmaskinsäkerhet\b", r"\bmachinery safety\b", r"\bfunctional safety\b",
]
GENERIC_IT_SUPPORT_TITLE_PATTERN = re.compile(
    r"\b(?:it[ -]*(?:&\s*av\s*)?support(?:tekniker|technician)?|"
    r"supporttekniker|support technician|help\s*desk|it[ -]tekniker|it technician)\b",
    re.IGNORECASE,
)
SPECIALIZED_SECURITY_PATTERNS = [
    r"\bsoc\b(?!\s*2)", r"\bsiem\b", r"\bsecurity operations\b",
    r"\bincident response\b", r"\bthreat hunting\b", r"\bthreat intelligence\b",
    r"\bpenetration[ -]*test(?:ing|er)?\b", r"\bpentest(?:ing|er|ning)?\b",
    r"\bethical hacking\b", r"\bvulnerability (?:assessment|management|testing)\b",
    r"\bnetwork security\b", r"\bnätverkssäkerhet\b", r"\bcloud security\b",
    r"\bcybersecurity\b", r"\bcybersäkerhet\b", r"\binformation security\b",
    r"\binformationssäkerhet\b", r"\bsecurity engineer\b", r"\bsäkerhetsingenjör\b",
    r"\bidentity and access management\b", r"\biam\b", r"\bpam\b",
    r"\bzero trust\b", r"\bendpoint security\b", r"\bedr\b", r"\bxdr\b",
    r"\bfirewall\b", r"\bbrandvägg(?:ar)?\b", r"\bpki\b",
    r"\bcryptograph(?:y|ic)\b", r"\bkryptering\b", r"\bdigital forensics\b",
]
# Description-only evidence must indicate actual security work or a specialist
# discipline, rather than a generic security phrase in a qualification list.
SECURITY_ROLE_PATTERNS = SPECIALIZED_SECURITY_PATTERNS + [
    r"\bsårbarhetshanter\w*\b", r"\bsäkerhetsgransk\w*\b",
    r"\bsäkerhetsanalys\w*\b", r"\bsäkerhetsincident\w*\b",
    r"\bsäkerhetshändelse\w*\b", r"\bbehörighets(?:styrning|hantering)\b",
    r"\båtkomstkontroll\w*\b", r"\bit[ -]?säkerhetsarbete\b",
]
SENIOR_ROLE_IN_OPENING = re.compile(
    r"\b(?:senior|lead|principal)\s+(?:[\w&/-]+\s+){0,3}"
    r"(?:engineer|developer|analyst|specialist|consultant|architect|administrator|professional)\b",
    re.IGNORECASE,
)


def _load_setting(key: str, default: str) -> str:
    with get_connection() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row[0] if row else default


def get_exclude_keywords() -> list[str]:
    raw = _load_setting("keywords_exclude", "\n".join(DEFAULT_EXCLUDE_KEYWORDS))
    return [word.strip().lower() for word in raw.splitlines() if word.strip()]


def clean_keyword_lines(raw: str, *, max_terms: int = 20) -> list[str]:
    """Clean user-entered literal words/phrases; they are never treated as regex."""
    out, seen = [], set()
    for line in (raw or "").splitlines():
        term = " ".join(line.split()).strip()[:80]
        key = term.casefold()
        if term and key not in seen and len(out) < max_terms:
            seen.add(key)
            out.append(term)
    return out


def get_custom_keywords() -> dict[str, list[str]]:
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT key, value FROM settings WHERE key IN (?, ?, ?, ?)",
            tuple(CUSTOM_SETTING_KEYS.values()),
        ).fetchall()
    values = {row["key"]: row["value"] for row in rows}
    return {name: clean_keyword_lines(values.get(key, "")) for name, key in CUSTOM_SETTING_KEYS.items()}


def _literal_patterns(terms: list[str]) -> list[str]:
    patterns = []
    for term in terms or []:
        value = re.escape(term.strip())
        value = re.sub(r"\\\s+", r"\\s+", value)
        if value:
            patterns.append(r"(?<!\w)" + value + r"(?!\w)")
    return patterns


def _has_pattern(text: str, patterns: list[str]) -> bool:
    text = (text or "").lower()
    return any(re.search(pattern, text) for pattern in patterns)


def _has_positive_lia_signal(text: str, custom_terms: list[str] | None = None) -> bool:
    """Hitta LIA/praktik/internship men ignorera uttryckligen nekande fraser."""
    text = (text or "").lower()
    # Custom LIA synonyms may refine a recognized placement phrase, but broad
    # words such as "trainee", "junior" or standalone "praktik" are never
    # sufficient to identify an internship.
    safe_custom_terms = [
        term for term in (custom_terms or [])
        if _has_pattern(term, LIA_DESCRIPTION_PATTERNS)
    ]
    negations = [
        r"\b(?:utbildning|introduktion|introduktionsprogram|grundutbildning)\s*(?:och|/)\s*praktik\b",
        r"\b(?:erfarenhet|experience)\b[^.!?;\n]{0,100}\b(?:praktik\w*|internship|intern)\b[^.!?;\n]*",
        r"\b(?:no|not|without)\b[^.!?;\n]{0,40}\b(?:lia|internship|intern|practical placement)\b",
        r"\b(?:not offering|not available for)\s+(?:an?\s+)?(?:lia|internship|intern)\b",
        r"\b(?:ingen|inget|inte|ej|utan)\s+(?:någon\s+)?(?:lia|praktik\w*|internship|intern)\b",
        r"\b(?:lia|internship|intern|praktik\w*)\s+(?:is\s+)?(?:not offered|not available|is closed)\b",
    ]
    for pattern in negations:
        text = re.sub(pattern, " ", text)
    for term in safe_custom_terms:
        escaped = re.escape(term.strip())
        text = re.sub(r"\b(?:no|not|without|ingen|inte|ej|utan)\b[^.!?;\n]{0,40}" + escaped, " ", text)
    return _has_pattern(
        text, LIA_DESCRIPTION_PATTERNS + _literal_patterns(safe_custom_terms)
    )


def _has_local_it_security_context(text: str) -> bool:
    """Match a broad security label only when nearby text makes it ICT-related."""
    text = (text or "").lower()
    for match in re.finditer(GENERIC_SECURITY_PATTERN, text, re.IGNORECASE):
        start = max(0, match.start() - 100)
        end = min(len(text), match.end() + 100)
        if LOCAL_ICT_CONTEXT_PATTERN.search(text[start:end]):
            return True
    return False


def classify_area(title: str, description: str, custom_keywords: dict[str, list[str]] | None = None) -> str:
    """Välj det område som har starkast stöd; titeln väger tyngre än texten."""
    title = (title or "").lower()
    description = (description or "").lower()
    custom_keywords = custom_keywords or {}
    ranked = []
    for order, area in enumerate(AREAS):
        custom_key = {"Blue Team": "blue", "Red Team": "red", "Övrig IT-säkerhet": "other"}[area]
        patterns = AREA_PATTERNS[area] + _literal_patterns(custom_keywords.get(custom_key, []))
        title_hits = sum(bool(re.search(pattern, title)) for pattern in patterns)
        desc_hits = sum(bool(re.search(pattern, description)) for pattern in patterns)
        score = title_hits * 3 + desc_hits
        if score:
            ranked.append((score, -order, area))
    if ranked:
        return max(ranked)[2]
    # Some career pages use a broad category label like "Säkerhet" next to
    # ICT specialties (e.g. network/server) instead of saying "IT-säkerhet".
    # Keep this fallback local to the same title/text window to avoid matching
    # unrelated employer boilerplate elsewhere on a long page.
    if _has_local_it_security_context(title) or _has_local_it_security_context(description):
        return "Övrig IT-säkerhet"
    return ""


def evaluate(title: str, description: str, exclude_kw: list[str] | None = None,
             custom_keywords: dict[str, list[str]] | None = None, *,
             security_description: str | None = None) -> tuple[int, str, str]:
    """Returnera (poäng, område, typ) för relevanta LIA-/praktikannonser."""
    title = title or ""
    description = description or ""
    title_lower = title.lower()
    custom_keywords = custom_keywords or {}
    exclude_kw = exclude_kw if exclude_kw is not None else get_exclude_keywords()
    if any(word and re.search(r"(?<!\w)" + re.escape(word) + r"(?!\w)", title_lower) for word in exclude_kw):
        return 0, "", ""
    if _has_pattern(title_lower, NON_TARGET_ROLE_PATTERNS):
        return 0, "", ""

    security_description = description if security_description is None else security_description
    title_lia = _has_pattern(title_lower, LIA_TITLE_PATTERNS)
    # In ads, accept LIA evidence from the title or the role summary/duties.
    # Do not treat unrelated footer/navigation/qualifications text as proof that
    # an ordinary employment position is an internship.
    description_lia = _has_positive_lia_signal(
        security_description, custom_keywords.get("lia", [])
    )
    if not (title_lia or description_lia):
        return 0, "", ""

    custom_area_patterns = []
    for key in ("blue", "red", "other"):
        custom_area_patterns.extend(_literal_patterns(custom_keywords.get(key, [])))
    title_security = _has_pattern(title_lower, TITLE_SECURITY_PATTERNS + custom_area_patterns)
    role_security = _has_pattern(security_description, SECURITY_ROLE_PATTERNS + custom_area_patterns)
    broad_lia_security = _has_pattern(description, TITLE_SECURITY_PATTERNS + custom_area_patterns)
    if not title_security and not role_security and not broad_lia_security:
        return 0, "", ""
    if (GENERIC_IT_SUPPORT_TITLE_PATTERN.search(title_lower)
            and not _has_pattern(f"{title} {security_description}", SPECIALIZED_SECURITY_PATTERNS + custom_area_patterns)):
        return 0, "", ""

    area_description = security_description if (title_security or role_security) else description
    area = classify_area(title, area_description, custom_keywords)
    if not area:
        return 0, "", ""

    score = 84 if title_lia else 70
    if _has_pattern(title_lower, AREA_PATTERNS[area]):
        score += 8
    return min(score, 100), area, "LIA / Praktik"
