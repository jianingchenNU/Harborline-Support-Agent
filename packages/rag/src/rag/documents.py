"""KB source documents: Markdown files with a YAML front matter (kb/*.md)."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, cast

import yaml

STATUSES = ("draft", "published", "superseded")
FRONT_MATTER_KEYS = (
    "doc_id",
    "title",
    "version",
    "status",
    "effective_from",
    "effective_to",
    "lang",
    "tags",
)
_FENCE = "---"


class KbDocumentError(ValueError):
    """A KB document (or a set of them) does not follow the format."""


@dataclass(frozen=True, slots=True)
class KbDocument:
    doc_id: str
    title: str
    version: str
    status: str
    effective_from: datetime
    effective_to: datetime | None
    lang: str
    tags: tuple[str, ...]
    body: str
    content_sha256: str  # of the whole file text (front matter included)

    @property
    def key(self) -> str:
        return f"{self.doc_id}@{self.version}"


def _split_front_matter(text: str, name: str) -> tuple[dict[str, Any], str]:
    lines = text.split("\n")
    if lines[0].strip() != _FENCE:
        raise KbDocumentError(f"{name}: the file must start with a '---' front-matter fence")
    for i in range(1, len(lines)):
        if lines[i].strip() != _FENCE:
            continue
        try:
            meta = yaml.safe_load("\n".join(lines[1:i]))
        except (yaml.YAMLError, ValueError) as exc:  # ValueError: a date such as 2026-13-45
            raise KbDocumentError(f"{name}: front matter is not valid YAML: {exc}") from exc
        if not isinstance(meta, dict):
            raise KbDocumentError(f"{name}: front matter must be a mapping")
        return cast("dict[str, Any]", meta), "\n".join(lines[i + 1 :])
    raise KbDocumentError(f"{name}: front matter has no closing '---' fence")


def _text(meta: dict[str, Any], key: str, name: str) -> str:
    value = meta[key]
    if not isinstance(value, str) or not value.strip():
        raise KbDocumentError(f"{name}: {key} must be a non-empty string")
    return value.strip()


def _utc(meta: dict[str, Any], key: str, name: str) -> datetime:
    value = meta[key]
    if isinstance(value, datetime):
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=UTC)
    raise KbDocumentError(f"{name}: {key} must be a date (YYYY-MM-DD)")


def parse_document(text: str, name: str) -> KbDocument:
    """Parse one document; `name` is used in error messages only."""
    meta, body = _split_front_matter(text, name)
    missing = [k for k in FRONT_MATTER_KEYS if k not in meta]
    if missing:
        raise KbDocumentError(f"{name}: front matter lacks {', '.join(missing)}")
    unknown = sorted(str(k) for k in meta if k not in FRONT_MATTER_KEYS)
    if unknown:
        raise KbDocumentError(f"{name}: unknown front-matter keys {', '.join(unknown)}")
    status = _text(meta, "status", name)
    if status not in STATUSES:
        raise KbDocumentError(f"{name}: status must be one of {', '.join(STATUSES)}")
    effective_from = _utc(meta, "effective_from", name)
    effective_to = None if meta["effective_to"] is None else _utc(meta, "effective_to", name)
    if effective_to is not None and effective_to <= effective_from:
        raise KbDocumentError(f"{name}: effective_to must be after effective_from")
    tags = meta["tags"]
    if not isinstance(tags, list) or not all(isinstance(t, str) for t in cast("list[Any]", tags)):
        raise KbDocumentError(f"{name}: tags must be a list of strings")
    return KbDocument(
        doc_id=_text(meta, "doc_id", name),
        title=_text(meta, "title", name),
        version=_text(meta, "version", name),
        status=status,
        effective_from=effective_from,
        effective_to=effective_to,
        lang=_text(meta, "lang", name),
        tags=tuple(cast("list[str]", tags)),
        body=body,
        content_sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
    )


def check_batch(docs: list[KbDocument]) -> None:
    """One (doc_id, version) once, and at most one published version per doc_id."""
    seen: set[tuple[str, str]] = set()
    published: set[str] = set()
    for d in docs:
        if (d.doc_id, d.version) in seen:
            raise KbDocumentError(f"{d.key} appears more than once")
        seen.add((d.doc_id, d.version))
        if d.status == "published":
            if d.doc_id in published:
                raise KbDocumentError(f"{d.doc_id} has more than one published version")
            published.add(d.doc_id)


def load_directory(kb_dir: Path) -> list[KbDocument]:
    """All `*.md` documents directly under `kb_dir`, in file-name order."""
    if not kb_dir.is_dir():
        raise KbDocumentError(f"{kb_dir} is not a directory")
    docs = [
        parse_document(p.read_text(encoding="utf-8"), p.name) for p in sorted(kb_dir.glob("*.md"))
    ]
    check_batch(docs)
    return docs


__all__ = [
    "FRONT_MATTER_KEYS",
    "STATUSES",
    "KbDocument",
    "KbDocumentError",
    "check_batch",
    "load_directory",
    "parse_document",
]
