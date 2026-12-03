"""Extract bi-temporal lifecycle fields and bilingual FTS metadata from YAML frontmatter."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Final

_METADATA_TEXT_KEYS: Final[tuple[str, ...]] = (
    "summary_id",
    "summary_en",
    "search_queries",
    "aliases",
    "project",
    "type",
    "domain",
)


def extract_bitemporal_metadata(
    frontmatter: dict[str, Any],
) -> tuple[str | None, str | None, str]:
    """Return normalized (note_status, note_updated, metadata_text)."""
    note_status = _normalize_status(frontmatter.get("status"))
    note_updated = _normalize_updated_date(frontmatter.get("updated"))
    metadata_text = _build_metadata_text(frontmatter)
    return note_status, note_updated, metadata_text


def _normalize_status(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip().lower()
    return normalized or None


def _normalize_updated_date(value: object) -> str | None:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str):
        cleaned = value.strip()
        if len(cleaned) >= 10:
            candidate = cleaned[:10]
            try:
                date.fromisoformat(candidate)
                return candidate
            except ValueError:
                return None
    return None


def _build_metadata_text(frontmatter: dict[str, Any]) -> str:
    parts: list[str] = []
    for key in _METADATA_TEXT_KEYS:
        _collect_text_values(frontmatter.get(key), parts)
    return " ".join(parts)


def _collect_text_values(value: object, out: list[str]) -> None:
    if isinstance(value, str):
        stripped = value.strip()
        if stripped:
            out.append(stripped)
        return
    if isinstance(value, list):
        for item in value:
            if isinstance(item, str):
                stripped = item.strip()
                if stripped:
                    out.append(stripped)
