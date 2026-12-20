"""RSS-insamling (sökmotorer via RSS + egna flöden).

Flöden hämtas enligt flödets egna villkor för personligt bruk.
"""
import re
from datetime import date

import feedparser

from app.collectors.http import fetch_text

_TAG_RE = re.compile(r"<[^>]+>")


def _strip_tags(text: str) -> str:
    return _TAG_RE.sub("", text or "").strip()


def _split_title_publisher(title: str, feed_name: str) -> tuple[str, str]:
    """Google/Bing News sätter 'Rubrik - Utgivare'. Dela upp vid behov."""
    if " - " in title:
        main, _, publisher = title.rpartition(" - ")
        if main.strip() and publisher.strip():
            return main.strip(), publisher.strip()
    return title.strip(), feed_name


def collect_feed(url: str, feed_name: str) -> list[dict]:
    """Hämta och tolka ett RSS-flöde. Returnerar lista med träffar."""
    content = fetch_text(url)
    parsed = feedparser.parse(content)
    items = []
    for entry in parsed.entries:
        title = (entry.get("title") or "").strip()
        if not title:
            continue
        clean_title, publisher = _split_title_publisher(title, feed_name)
        description = _strip_tags(entry.get("summary") or entry.get("description") or "")
        published_at = ""
        published_parts = entry.get("published_parsed") or entry.get("updated_parsed")
        if published_parts:
            try:
                published_at = date(*published_parts[:3]).isoformat()
            except (TypeError, ValueError):
                published_at = ""
        items.append(
            {
                "title": clean_title,
                "company": publisher,
                "url": entry.get("link", ""),
                "description": description,
                "published_at": published_at,
                "location": "",
            }
        )
    return items
