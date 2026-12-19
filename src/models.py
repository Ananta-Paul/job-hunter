"""Shared data structures and normalization utilities."""

from dataclasses import dataclass, field
import hashlib
import re
from bs4 import BeautifulSoup


@dataclass
class JobRecord:
    """Normalized representation of a fetched job posting."""

    source: str
    company: str
    title: str
    location: str
    url: str
    description: str = ""
    posted_at: str = ""
    external_id: str = ""
    score: int = 0
    keyword_score: int = 0
    location_tier: str = "Other"
    matched_skills: list[str] = field(default_factory=list)
    ai_score: int | None = None
    ai_reason: str = ""
    ai_pitch: str = ""
    ai_evaluated: bool = False
    filter_status: str = "not_filtered"  # not_filtered | filtered | not_matched

    @property
    def uid(self) -> str:
        """Stable deduplication ID derived from normalized URL or source/title."""
        base = self.url.strip().rstrip("/").lower()
        if not base:
            base = f"{self.source}|{self.company}|{self.title}|{self.location}".lower()
        return hashlib.sha256(base.encode("utf-8")).hexdigest()[:24]


def strip_html(raw_html: str, max_len: int = 2500) -> str:
    """Convert HTML snippets into collapsed plain text."""
    if not raw_html:
        return ""
    if "<" in raw_html and ">" in raw_html:
        text = BeautifulSoup(raw_html, "html.parser").get_text(" ", strip=True)
    else:
        text = raw_html
    cleaned = re.sub(r"\s+", " ", text).strip()
    return cleaned[:max_len]
