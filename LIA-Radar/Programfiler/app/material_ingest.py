"""Local document and public-link text extraction for the material inbox.

Uploaded originals are processed in memory and never written to disk. Extracted
text is intentionally capped before it is passed to the review workflow.
"""
from __future__ import annotations

import csv
import io
import ipaddress
import json
import re
import unicodedata
from email import policy
from email.parser import BytesParser
import socket
import zipfile
from html.parser import HTMLParser
from pathlib import PurePosixPath
from urllib.parse import urljoin, urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser

import requests
from requests.adapters import HTTPAdapter
from urllib3 import PoolManager

MAX_FILE_BYTES = 8 * 1024 * 1024
MAX_TEXT_CHARS = 60_000
MAX_COMPANY_RECORDS = 500
MAX_LINK_BYTES = 2 * 1024 * 1024
MAX_LINKS_PER_BATCH = 10
MAX_REDIRECTS = 4
USER_AGENT = "LIA-Radar/1.0 (user-submitted source review)"
_ALLOWED_EXTENSIONS = {".pdf", ".docx", ".xlsx", ".pptx", ".txt", ".md", ".csv", ".html", ".htm", ".eml"}


class ExtractionError(ValueError):
    """A safe, user-displayable extraction error."""


class _TextHTMLParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.title_parts: list[str] = []
        self._skip = 0
        self._in_title = False
        self.links: list[dict[str, str]] = []
        self._active_link: dict | None = None

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag == "a" and not self._skip:
            href = dict(attrs).get("href", "")
            self._active_link = {"href": href[:2048], "text": []} if href else None
        if tag in {"script", "style", "noscript", "svg", "iframe", "form"}:
            self._skip += 1
        if tag == "title":
            self._in_title = True
        if tag in {"p", "br", "div", "li", "tr", "h1", "h2", "h3", "section", "article"}:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag == "a" and self._active_link:
            text = _normalize_text(" ".join(self._active_link["text"]))[:300]
            if text and len(self.links) < 200:
                self.links.append({"href": self._active_link["href"], "text": text})
            self._active_link = None
        if tag in {"script", "style", "noscript", "svg", "iframe", "form"} and self._skip:
            self._skip -= 1
        if tag == "title":
            self._in_title = False
        if tag in {"p", "br", "div", "li", "tr", "h1", "h2", "h3", "section", "article"}:
            self.parts.append("\n")

    def handle_data(self, data):
        if self._in_title:
            self.title_parts.append(data)
        if not self._skip and self._active_link is not None:
            self._active_link["text"].append(data)
        if not self._skip:
            self.parts.append(data)

    def text(self) -> str:
        return _normalize_text(" ".join(self.parts))[:MAX_TEXT_CHARS]

    def title(self) -> str:
        return _normalize_text(" ".join(self.title_parts))[:220]


def _normalize_text(value: str) -> str:
    lines = [" ".join(line.split()) for line in (value or "").replace("\x00", "").splitlines()]
    return "\n".join(line for line in lines if line).strip()


def _check_ooxml_zip(data: bytes) -> None:
    """Reject suspiciously large or highly compressed Office containers."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            infos = archive.infolist()
            if len(infos) > 2_000:
                raise ExtractionError("Dokumentpaketet innehåller för många delar.")
            total = 0
            for info in infos:
                # Office archives must not contain absolute or parent-traversal names.
                path = PurePosixPath(info.filename)
                if path.is_absolute() or ".." in path.parts:
                    raise ExtractionError("Dokumentet innehåller en ogiltig intern sökväg.")
                total += info.file_size
                if total > 32 * 1024 * 1024:
                    raise ExtractionError("Dokumentet är för stort efter uppackning.")
                if info.file_size > 0 and info.compress_size == 0:
                    raise ExtractionError("Dokumentet har ett ogiltigt komprimeringsformat.")
                if info.compress_size and info.file_size / info.compress_size > 150:
                    raise ExtractionError("Dokumentets komprimeringsgrad är för hög.")
    except zipfile.BadZipFile as exc:
        raise ExtractionError("Filen är inte ett giltigt Office-dokument.") from exc


def _decode_text(data: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "cp1252"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def extract_document(filename: str, data: bytes) -> tuple[str, str]:
    """Extract (title, text) from a supported local document, without saving it."""
    name = (filename or "dokument").replace("\\", "/").split("/")[-1]
    suffix = PurePosixPath((filename or "").replace("\\", "/").split("/")[-1]).suffix.lower()
    if suffix not in _ALLOWED_EXTENSIONS:
        raise ExtractionError("Filtypen stöds inte. Använd PDF, DOCX, XLSX, PPTX, TXT, MD, CSV, HTML eller EML.")
    if not data:
        raise ExtractionError("Filen är tom.")
    if len(data) > MAX_FILE_BYTES:
        raise ExtractionError("Varje fil får vara högst 8 MB.")

    if suffix in {".txt", ".md", ".csv"}:
        raw = _decode_text(data)
        if suffix == ".csv":
            try:
                rows = csv.reader(io.StringIO(raw))
                raw = "\n".join(" | ".join(cell.strip() for cell in row) for row in rows)
            except csv.Error as exc:
                raise ExtractionError("CSV-filen kunde inte läsas.") from exc
        return name[:220], _normalize_text(raw)[:MAX_TEXT_CHARS]

    if suffix in {".html", ".htm"}:
        parser = _TextHTMLParser()
        try:
            parser.feed(_decode_text(data))
            parser.close()
        except Exception as exc:
            raise ExtractionError("HTML-filen kunde inte läsas.") from exc
        return parser.title() or name[:220], parser.text()

    if suffix == ".eml":
        try:
            message = BytesParser(policy=policy.default).parsebytes(data)
            subject = str(message.get("subject", "")).strip()[:220] or name[:220]
            headers = []
            for label, key in (("Ämne", "subject"), ("Från", "from"), ("Datum", "date")):
                value = str(message.get(key, "")).strip()
                if value:
                    headers.append(f"{label}: {value[:300]}")
            plain_parts, html_parts = [], []
            parts = message.walk() if message.is_multipart() else [message]
            for part in parts:
                if part.get_content_disposition() == "attachment":
                    continue
                content_type = part.get_content_type().lower()
                if content_type not in {"text/plain", "text/html"}:
                    continue
                try:
                    body = part.get_content()
                except Exception:
                    body = _decode_text(part.get_payload(decode=True) or b"")
                if content_type == "text/plain":
                    plain_parts.append(str(body))
                else:
                    html_parts.append(str(body))
            if plain_parts:
                body_text = "\\n".join(plain_parts)
            elif html_parts:
                parser = _TextHTMLParser()
                parser.feed("\\n".join(html_parts))
                parser.close()
                body_text = parser.text()
            else:
                body_text = ""
            return subject, _normalize_text("\\n".join(headers + [body_text]))[:MAX_TEXT_CHARS]
        except ExtractionError:
            raise
        except Exception as exc:
            raise ExtractionError("E-postfilen kunde inte läsas.") from exc

    if suffix in {".docx", ".xlsx", ".pptx"}:
        _check_ooxml_zip(data)

    if suffix == ".pdf":
        try:
            from pypdf import PdfReader
            reader = PdfReader(io.BytesIO(data), strict=True)
            if reader.is_encrypted:
                raise ExtractionError("Lösenordsskyddade PDF-filer stöds inte.")
            parts = []
            for page in reader.pages[:100]:
                try:
                    page_text = page.extract_text(extraction_mode="layout")
                except TypeError:
                    page_text = page.extract_text()
                parts.append(page_text or "")
                if sum(map(len, parts)) >= MAX_TEXT_CHARS:
                    break
            text = _normalize_text("\n".join(parts))[:MAX_TEXT_CHARS]
        except ExtractionError:
            raise
        except ImportError as exc:
            raise ExtractionError("PDF-läsaren är inte installerad. Installera projektets beroenden först.") from exc
        except Exception as exc:
            raise ExtractionError("PDF-filen kunde inte läsas. Skannade PDF:er kräver OCR.") from exc
        return name[:220], text

    if suffix == ".docx":
        try:
            from docx import Document
            doc = Document(io.BytesIO(data))
            parts = [p.text for p in doc.paragraphs]
            for table in doc.tables[:30]:
                for row in table.rows[:300]:
                    parts.append(" | ".join(cell.text for cell in row.cells))
                    if sum(map(len, parts)) >= MAX_TEXT_CHARS:
                        break
            return name[:220], _normalize_text("\n".join(parts))[:MAX_TEXT_CHARS]
        except ImportError as exc:
            raise ExtractionError("DOCX-läsaren är inte installerad. Installera projektets beroenden först.") from exc
        except Exception as exc:
            raise ExtractionError("DOCX-filen kunde inte läsas.") from exc

    if suffix == ".xlsx":
        try:
            from openpyxl import load_workbook
            workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
            parts = []
            try:
                for sheet in workbook.worksheets[:20]:
                    parts.append(f"Blad: {sheet.title}")
                    for row in sheet.iter_rows(max_row=500, max_col=40, values_only=True):
                        cells = [str(v).strip() for v in row if v is not None and str(v).strip()]
                        if cells:
                            parts.append(" | ".join(cells))
                        if sum(map(len, parts)) >= MAX_TEXT_CHARS:
                            break
                    if sum(map(len, parts)) >= MAX_TEXT_CHARS:
                        break
            finally:
                workbook.close()
            return name[:220], _normalize_text("\n".join(parts))[:MAX_TEXT_CHARS]
        except ImportError as exc:
            raise ExtractionError("XLSX-läsaren är inte installerad. Installera projektets beroenden först.") from exc
        except Exception as exc:
            raise ExtractionError("XLSX-filen kunde inte läsas.") from exc

    if suffix == ".pptx":
        try:
            from pptx import Presentation
            presentation = Presentation(io.BytesIO(data))
            parts = []
            for slide in presentation.slides[:100]:
                for shape in slide.shapes:
                    if getattr(shape, "has_text_frame", False):
                        parts.append(shape.text)
                    if getattr(shape, "has_table", False):
                        for row in shape.table.rows:
                            parts.append(" | ".join(cell.text for cell in row.cells))
                    if sum(map(len, parts)) >= MAX_TEXT_CHARS:
                        break
                if sum(map(len, parts)) >= MAX_TEXT_CHARS:
                    break
            return name[:220], _normalize_text("\n".join(parts))[:MAX_TEXT_CHARS]
        except ImportError as exc:
            raise ExtractionError("PPTX-läsaren är inte installerad. Installera projektets beroenden först.") from exc
        except Exception as exc:
            raise ExtractionError("PPTX-filen kunde inte läsas.") from exc

    raise ExtractionError("Filtypen stöds inte.")


_COMPANY_FIELD_ALIASES = {
    "company_name": {
        "company", "company name", "employer", "employer name", "organization", "organisation",
        "business", "företag", "företagsnamn", "arbetsgivare", "organisation", "bolag", "namn företag", "name", "namn",
    },
    "website": {"website", "company website", "webbplats", "företagets webbplats", "företagswebb", "företagshemsida", "hemsida", "webbsida", "url", "webbadress"},
    "location": {"location", "city", "town", "ort", "plats", "stad", "kommun"},
    "street_address": {"address", "street address", "office address", "gatuadress", "adress", "besöksadress", "postadress", "gata"},
    "county": {"county", "region", "län"},
    "contact_name": {"contact", "contact name", "contact person", "kontakt", "kontaktperson", "kontakt namn"},
    "contact_role": {"contact role", "contact title", "role", "job title", "befattning", "kontaktroll", "kontakttitel"},
    "contact_email": {"email", "e-mail", "email address", "e-mail address", "contact email", "contact e-mail", "kontakt epost", "kontakt e-post", "kontakt epostadress", "epost", "e-post", "mail"},
    "contact_phone": {"phone", "telephone", "tel", "mobile", "phone number", "contact phone", "telefon", "mobil", "telefonnummer"},
    "notes": {"notes", "note", "description", "details", "anteckningar", "anteckning", "information", "övrigt"},
}


def _header_key(value) -> str:
    text = unicodedata.normalize("NFKD", str(value or "")).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", " ", text.casefold()).strip()


_COMPANY_HEADERS = {
    _header_key(alias): field
    for field, aliases in _COMPANY_FIELD_ALIASES.items()
    for alias in aliases
}


def _grid_records(rows) -> list[dict]:
    """Recognize employer/contact tables from a row/column grid."""
    materialized = [list(row) for row in rows]
    best = None
    for header_index, row in enumerate(materialized[:100]):
        mapped = {}
        for col_index, cell in enumerate(row[:80]):
            key = _COMPANY_HEADERS.get(_header_key(cell))
            if key and key not in mapped:
                mapped[key] = col_index
        if "company_name" in mapped and (best is None or len(mapped) > len(best[1])):
            best = (header_index, mapped)
    if best is None:
        return []
    header_index, mapped = best
    headers = materialized[header_index]
    records = []
    for row in materialized[header_index + 1:]:
        record = {}
        for field, col_index in mapped.items():
            if col_index < len(row) and row[col_index] is not None:
                value = " ".join(str(row[col_index]).split()).strip()
                if value:
                    record[field] = value[:1200 if field == "notes" else 300]
        known_columns = set(mapped.values())
        extras = []
        for col_index, header in enumerate(headers[:80]):
            if col_index in known_columns or col_index >= len(row) or header is None:
                continue
            value = " ".join(str(row[col_index] or "").split()).strip()
            header = " ".join(str(header).split()).strip()
            if header and value:
                extras.append(f"{header}: {value}")
        if extras:
            prior = record.get("notes", "")
            record["notes"] = (prior + "\n" + "\n".join(extras)).strip()[:1200]
        name = record.get("company_name", "")
        if name and _header_key(name) not in _COMPANY_HEADERS:
            records.append(record)
        if len(records) >= MAX_COMPANY_RECORDS:
            break
    return records


def _delimited_text_records(text: str) -> list[dict]:
    """Read simple pipe/tab tables and clearly-labelled employer blocks in PDF/text."""
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    candidates = []
    for line in lines[:1000]:
        delimiter = "|" if "|" in line else "\t" if "\t" in line else None
        if delimiter:
            candidates.append([cell.strip() for cell in line.split(delimiter)])
        elif re.search(r"\s{2,}", line):
            candidates.append([cell.strip() for cell in re.split(r"\s{2,}", line)])
    table_records = _grid_records(candidates)
    if table_records:
        return table_records[:MAX_COMPANY_RECORDS]

    label_to_field = {}
    for alias, field in ((alias, key) for key, aliases in _COMPANY_FIELD_ALIASES.items() for alias in aliases):
        label_to_field[_header_key(alias)] = field
    records, current = [], {}
    for line in lines:
        match = re.match(r"^\s*([^:：|]{2,50})\s*[:：|]\s*(.*?)\s*$", line)
        if not match:
            continue
        label = match.group(1).strip()[:80]
        field = label_to_field.get(_header_key(label))
        value = match.group(2).strip()
        if not value:
            continue
        if field == "company_name":
            if current.get("company_name"):
                records.append(current)
            current = {"company_name": value[:200]}
        elif current.get("company_name"):
            if field:
                current.setdefault(field, value[:1200 if field == "notes" else 300])
            else:
                current["notes"] = (current.get("notes", "") + f"\n{label}: {value}").strip()[:1200]
    if current.get("company_name"):
        records.append(current)
    return records[:MAX_COMPANY_RECORDS]


def _pdf_table_records(data: bytes) -> list[dict]:
    """Use layout/table extraction for PDFs before falling back to flattened text."""
    try:
        import pdfplumber
    except ImportError:
        return []
    found = []
    settings = (
        None,
        {
            "vertical_strategy": "text", "horizontal_strategy": "text",
            "min_words_vertical": 2, "min_words_horizontal": 1,
            "text_x_tolerance": 3, "text_y_tolerance": 3,
        },
    )
    try:
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            for page in pdf.pages[:100]:
                for table_settings in settings:
                    try:
                        tables = page.extract_tables(table_settings=table_settings) if table_settings else page.extract_tables()
                    except Exception:
                        continue
                    for table in tables or []:
                        rows = [[cell or "" for cell in row] for row in table if row]
                        records = _grid_records(rows)
                        if records:
                            found.extend(records)
                            if len(found) >= MAX_COMPANY_RECORDS:
                                return _dedupe_company_records(found)
                    if found:
                        break
    except Exception:
        return _dedupe_company_records(found)
    return _dedupe_company_records(found)


def _dedupe_company_records(records: list[dict]) -> list[dict]:
    """Collapse repeated exact employer names, retaining conflicting values in notes."""
    merged, positions = [], {}
    for source in records[:MAX_COMPANY_RECORDS]:
        row = dict(source)
        key = _header_key(row.get("company_name", ""))
        if not key:
            continue
        if key not in positions:
            positions[key] = len(merged)
            merged.append(row)
            continue
        target = merged[positions[key]]
        conflicts = []
        for field, value in row.items():
            if field == "company_name" or not value:
                continue
            if not target.get(field):
                target[field] = value
            elif target[field].casefold() != str(value).casefold():
                conflicts.append(f"{field}: {value}")
        if conflicts:
            existing = target.get("notes", "")
            target["notes"] = (existing + "\nDubblettrad – kontrollera alternativa uppgifter: " + "; ".join(conflicts)).strip()[:1200]
    return merged


def extract_company_records(filename: str, data: bytes, extracted_text: str = "") -> list[dict]:
    """Extract structured employer rows where a document has recognizable labels."""
    suffix = PurePosixPath((filename or "").replace("\\", "/").split("/")[-1]).suffix.lower()
    try:
        if suffix == ".xlsx":
            from openpyxl import load_workbook
            workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
            try:
                for sheet in workbook.worksheets[:20]:
                    sheet_rows = []
                    for cells in sheet.iter_rows(max_row=1000, max_col=80):
                        values = []
                        for cell in cells:
                            value = cell.value
                            number_format = str(cell.number_format or "")
                            if isinstance(value, (int, float)) and not isinstance(value, bool) and number_format and set(number_format) <= {"0"}:
                                value = str(int(value)).zfill(len(number_format))
                            values.append(value)
                        sheet_rows.append(values)
                    records = _grid_records(sheet_rows)
                    if records:
                        return _dedupe_company_records(records)
            finally:
                workbook.close()
        elif suffix == ".csv":
            raw = _decode_text(data)
            try:
                try:
                    dialect = csv.Sniffer().sniff(raw[:4096], delimiters=",;\\t|")
                except csv.Error:
                    dialect = csv.excel
                records = _grid_records(list(csv.reader(io.StringIO(raw), dialect=dialect)))
                if records:
                    return _dedupe_company_records(records)
            except csv.Error:
                pass
        elif suffix == ".pdf":
            records = _pdf_table_records(data)
            if records:
                return records
        elif suffix == ".docx":
            # Native tables in office files are clearer than flattened paragraph text.
            from docx import Document
            doc = Document(io.BytesIO(data))
            for table in doc.tables[:30]:
                records = _grid_records([[cell.text for cell in row.cells] for row in table.rows[:1000]])
                if records:
                    return _dedupe_company_records(records)
    except Exception:
        # Ordinary text extraction still succeeds; an unsupported table layout
        # simply falls back to the labelled-text parser below.
        pass
    return _dedupe_company_records(_delimited_text_records(extracted_text))


class _PinnedIPAdapter(HTTPAdapter):
    """Connect to a prevalidated IP while retaining the original Host and TLS identity."""

    def __init__(self, hostname: str, address: str, *, tls: bool):
        self.hostname = hostname
        self.address = address
        self.tls = tls
        super().__init__(max_retries=0)

    def init_poolmanager(self, connections, maxsize, block=False, **pool_kwargs):
        if self.tls:
            pool_kwargs.update(server_hostname=self.hostname, assert_hostname=self.hostname)
        self.poolmanager = PoolManager(
            num_pools=connections, maxsize=maxsize, block=block, **pool_kwargs
        )

    def send(self, request, **kwargs):
        original_url = request.url
        parsed = urlsplit(original_url)
        address = self.address
        try:
            if ipaddress.ip_address(address).version == 6:
                address = f"[{address}]"
        except ValueError as exc:  # Only parsed IP literals are accepted here.
            raise ExtractionError("Den godkända nätverksadressen är ogiltig.") from exc
        pinned_netloc = address + (f":{parsed.port}" if parsed.port else "")
        request.headers["Host"] = parsed.netloc
        request.url = urlunsplit((parsed.scheme, pinned_netloc, parsed.path, parsed.query, ""))
        response = super().send(request, **kwargs)
        response.url = original_url
        if response.request is not None:
            response.request.url = original_url
        return response


def _validate_public_url(url: str, *, with_target: bool = False):
    """Validate a public HTTP(S) URL and optionally return the exact IP to pin."""
    value = (url or "").strip()
    if len(value) > 2048:
        raise ExtractionError("Länken är för lång.")
    try:
        parsed = urlsplit(value)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
            raise ExtractionError("Endast fullständiga http- och https-länkar stöds.")
        if parsed.username or parsed.password:
            raise ExtractionError("Länkar med inbäddade användaruppgifter stöds inte.")
        if parsed.port not in (None, 80, 443):
            raise ExtractionError("Länkar till ovanliga portar hämtas inte.")
        host = parsed.hostname.rstrip(".").lower()
        if host == "localhost" or host.endswith(".localhost") or host.endswith(".local"):
            raise ExtractionError("Lokala eller interna nätverksadresser hämtas inte.")
        try:
            literal = ipaddress.ip_address(host)
        except ValueError:
            literal = None
        if literal is not None:
            addresses = [str(literal)]
            tls_name = str(literal)
        else:
            host_ascii = host.encode("idna").decode("ascii")
            records = socket.getaddrinfo(
                host_ascii, parsed.port or (443 if parsed.scheme == "https" else 80),
                type=socket.SOCK_STREAM,
            )
            addresses = sorted({record[4][0].split("%", 1)[0] for record in records})
            tls_name = host_ascii
        if not addresses:
            raise ExtractionError("Värdnamnet kunde inte slås upp.")
        for address in addresses:
            if not ipaddress.ip_address(address).is_global:
                raise ExtractionError("Länken pekar inte på en offentlig adress och hämtas inte.")
    except ExtractionError:
        raise
    except (ValueError, OSError, UnicodeError) as exc:
        raise ExtractionError("Länken är ogiltig eller kunde inte kontrolleras.") from exc
    if with_target:
        return value, tls_name, addresses[0]
    return value


def _pinned_get(url: str, hostname: str, address: str, *, headers: dict,
                timeout, stream: bool, allow_redirects: bool = False):
    """HTTP GET with DNS bypassed after validation, including for TLS verification."""
    session = requests.Session()
    session.trust_env = False
    session.mount("http://", _PinnedIPAdapter(hostname, address, tls=False))
    session.mount("https://", _PinnedIPAdapter(hostname, address, tls=True))
    try:
        response = session.get(
            url, headers=headers, timeout=timeout, stream=stream,
            allow_redirects=allow_redirects,
        )
    except Exception:
        session.close()
        raise
    response._lia_pinned_session = session
    return response


def _close_pinned_response(response) -> None:
    try:
        response.close()
    finally:
        session = getattr(response, "_lia_pinned_session", None)
        if session is not None:
            session.close()


def validate_public_link(url: str) -> str:
    """Validate a manually saved HTTP(S) link without performing a DNS lookup."""
    value = (url or "").strip()
    if len(value) > 2048:
        raise ExtractionError("Länken är för lång.")
    try:
        parsed = urlsplit(value)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
            raise ExtractionError("Endast fullständiga http- och https-länkar stöds.")
        if parsed.username or parsed.password:
            raise ExtractionError("Länkar med inbäddade användaruppgifter stöds inte.")
        if parsed.port not in (None, 80, 443):
            raise ExtractionError("Länkar till ovanliga portar stöds inte.")
        host = parsed.hostname.rstrip(".").lower()
        if host == "localhost" or host.endswith(".localhost") or host.endswith(".local"):
            raise ExtractionError("Lokala eller interna nätverksadresser sparas inte.")
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            address = None
        if address is not None and not address.is_global:
            raise ExtractionError("Länkar till privata nätverksadresser sparas inte.")
    except ExtractionError:
        raise
    except ValueError as exc:
        raise ExtractionError("Länken är ogiltig.") from exc
    return value


def _robots_permits(url: str, hostname: str, address: str) -> bool:
    parsed = urlsplit(url)
    robots_url = urlunsplit((parsed.scheme, parsed.netloc, "/robots.txt", "", ""))
    response = None
    try:
        response = _pinned_get(
            robots_url, hostname, address, headers={"User-Agent": USER_AGENT},
            timeout=(4, 5), allow_redirects=False, stream=True,
        )
        if response.status_code == 404:
            return True
        if response.status_code != 200:
            return False
        body = bytearray()
        for chunk in response.iter_content(8192):
            body.extend(chunk)
            if len(body) > 256 * 1024:
                return False
        parser = RobotFileParser()
        parser.set_url(robots_url)
        parser.parse(bytes(body).decode("utf-8", errors="replace").splitlines())
        return parser.can_fetch(USER_AGENT, url)
    except requests.RequestException:
        return False
    finally:
        if response is not None:
            _close_pinned_response(response)


def fetch_public_page(url: str, *, include_links: bool = False) -> tuple:
    """Fetch a public text page safely; optionally return its bounded anchor list."""
    current = url
    for redirect in range(MAX_REDIRECTS + 1):
        current, hostname, pinned_ip = _validate_public_url(current, with_target=True)
        host = urlsplit(current).hostname
        if host and host.lower().endswith("linkedin.com"):
            raise ExtractionError("LinkedIn hämtas inte automatiskt. Spara länken och klistra in utdraget manuellt.")
        if not _robots_permits(current, hostname, pinned_ip):
            raise ExtractionError("Hämtning nekades av robots.txt eller kunde inte kontrolleras. Länken kan ändå sparas manuellt.")
        try:
            response = _pinned_get(
                current, hostname, pinned_ip,
                headers={"User-Agent": USER_AGENT, "Accept": "text/html,text/plain,application/xhtml+xml,application/pdf"},
                timeout=(5, 10), allow_redirects=False, stream=True,
            )
        except requests.RequestException as exc:
            raise ExtractionError("Sidan kunde inte hämtas. Du kan ändå spara länken och lägga till text manuellt.") from exc
        try:
            if response.is_redirect or response.is_permanent_redirect:
                location = response.headers.get("Location")
                if not location or redirect >= MAX_REDIRECTS:
                    raise ExtractionError("Sidan omdirigerar på ett sätt som inte kan följas säkert.")
                current = urljoin(current, location)
                continue
            if response.status_code < 200 or response.status_code >= 300:
                raise ExtractionError(f"Sidan svarade med HTTP {response.status_code}. Länken kan ändå sparas manuellt.")
            content_type = (response.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
            if content_type not in {"text/html", "application/xhtml+xml", "text/plain", "application/pdf"}:
                raise ExtractionError("Länken pekar inte på en HTML-, text- eller PDF-sida.")
            content_length = response.headers.get("Content-Length")
            if content_length and content_length.isdigit() and int(content_length) > MAX_LINK_BYTES:
                raise ExtractionError("Webbsidan är för stor för säker import.")
            body = bytearray()
            for chunk in response.iter_content(16 * 1024):
                body.extend(chunk)
                if len(body) > MAX_LINK_BYTES:
                    raise ExtractionError("Webbsidan är för stor för säker import.")
            final_url = response.url or current
        finally:
            _close_pinned_response(response)
        links = []
        if content_type == "application/pdf":
            title, text = extract_document("linked.pdf", bytes(body))
        elif content_type == "text/plain":
            title, text = final_url, _normalize_text(_decode_text(bytes(body)))[:MAX_TEXT_CHARS]
        else:
            parser = _TextHTMLParser()
            parser.feed(_decode_text(bytes(body)))
            parser.close()
            title, text, links = parser.title() or final_url, parser.text(), parser.links
        result = (title[:220], text[:MAX_TEXT_CHARS], final_url)
        return (*result, links) if include_links else result
    raise ExtractionError("För många omdirigeringar.")


def draft_json(text: str, source_name: str, source_url: str) -> str:
    """Build a conservative structured draft using the existing local rules."""
    from app.company_import import analyze_pasted_text
    draft = analyze_pasted_text(text)
    draft["source_name"] = (source_name or "Manuell källa")[:160]
    draft["source_url"] = source_url or ""
    draft["status"] = draft.get("status") or "historical_signal"
    return json.dumps(draft, ensure_ascii=False)
