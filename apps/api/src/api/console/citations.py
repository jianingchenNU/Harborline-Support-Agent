"""The citations of a draft, with the document and section behind a `kb` id (rest-api.md)."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import cast, get_args

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api.console.models import Citation, CitationKind, KbSource

KINDS = frozenset(get_args(CitationKind))
_TITLES = text(
    "SELECT doc_id, version, title FROM app.kb_documents"
    " WHERE doc_id || ':' || version = ANY(CAST(:keys AS text[]))"
)
_SECTIONS = text(
    "SELECT chunk_id, section_path FROM app.kb_chunks WHERE chunk_id = ANY(CAST(:ids AS text[]))"
)


def _split(chunk_id: str) -> tuple[str, str]:
    """(doc_id, version) of `<doc_id>:<version>:<ordinal>`."""
    doc_id, version = [*chunk_id.rsplit(":", 2), "", ""][:2]
    return doc_id, version


@dataclass(frozen=True)
class Citations:
    """What the knowledge base holds now of the sources of some drafts."""

    titles: dict[tuple[str, str], str] = field(default_factory=dict[tuple[str, str], str])
    sections: dict[str, list[str]] = field(default_factory=dict[str, list[str]])

    @classmethod
    async def load(cls, session: AsyncSession, drafts: Iterable[Sequence[str]]) -> Citations:
        chunks = sorted({i[3:] for ids in drafts for i in ids if i.startswith("kb:")})
        if not chunks:
            return cls()
        keys = sorted({":".join(_split(c)) for c in chunks})
        titles = await session.execute(_TITLES, {"keys": keys})
        sections = await session.execute(_SECTIONS, {"ids": chunks})
        return cls(
            {(r.doc_id, r.version): r.title for r in titles},
            {r.chunk_id: list(r.section_path) for r in sections},
        )

    def of(self, ids: Sequence[str]) -> list[Citation]:
        """An id of no known kind is left out: the contract cannot name it."""
        found: list[Citation] = []
        for cited in dict.fromkeys(ids):
            kind, _, rest = cited.partition(":")
            if kind in KINDS:
                kb = self._source(rest) if kind == "kb" else None
                found.append(Citation(id=cited, kind=cast(CitationKind, kind), kb=kb))
        return found

    def _source(self, chunk_id: str) -> KbSource:
        doc_id, version = _split(chunk_id)
        title = self.titles.get((doc_id, version))
        path = self.sections.get(chunk_id)
        # the stored path starts with the title of the document
        section = None if path is None else path[1:]
        return KbSource(doc_id=doc_id, version=version, title=title, section=section)


__all__ = ["Citations"]
