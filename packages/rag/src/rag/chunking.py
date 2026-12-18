"""One section is one chunk (owner review 2026-12-17).

A section is the text under one heading (the text before the first sub-heading only; every
heading starts its own section). The document title is the root of every section path. A
section is split only when header + text exceeds `MAX_CHUNK_TOKENS`: at top-level Markdown
blocks, never inside one, and the last block of a part is repeated at the start of the next
(not when it is a table: a table closes its part and is never repeated).

The context header is deterministic (document title, section path, effective dates); nothing
here calls a model.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass

from markdown_it import MarkdownIt

from rag.documents import KbDocument

MAX_CHUNK_TOKENS = 500
_HEADER_SEPARATOR = "\n\n"
_BLOCK_SEPARATOR = "\n\n"


def estimate_tokens(text: str) -> int:
    """Upper-bound style estimate without a tokenizer: ceil(UTF-8 bytes / 3)."""
    return (len(text.encode("utf-8")) + 2) // 3


@dataclass(frozen=True, slots=True)
class Chunk:
    doc_id: str
    version: str
    chunk_id: str  # "<doc_id>:<version>:<ordinal, 3 digits>"
    ordinal: int
    section_path: tuple[str, ...]
    heading: str
    context_header: str
    text: str  # Markdown source of the section (or of the part), stripped
    content: str  # context_header + blank line + text: what is embedded and searched
    token_estimate: int  # of content
    content_sha256: str  # of content


@dataclass(frozen=True, slots=True)
class _Block:
    start: int  # first source line
    is_table: bool


@dataclass(slots=True)
class _Section:
    path: tuple[str, ...]
    start: int  # first source line after the heading
    end: int  # line after the last one
    blocks: list[_Block]


def context_header(doc: KbDocument, section_path: tuple[str, ...]) -> str:
    until = (
        "until further notice"
        if doc.effective_to is None
        else f"to {doc.effective_to.date().isoformat()}"
    )
    return (
        f"Document: {doc.title} ({doc.doc_id} {doc.version})\n"
        f"Section: {' > '.join(section_path)}\n"
        f"Effective: from {doc.effective_from.date().isoformat()} {until}"
    )


def section_text(content: str) -> str:
    """The section text of a stored chunk content (`context_header` + blank line + text): what
    follows the header. The header has no blank line, so the first one ends it."""
    header, separator, body = content.partition(_HEADER_SEPARATOR)
    if not separator or not header.startswith("Document: "):
        raise ValueError("content does not start with a context header")
    return body


def rerank_text(title: str, section_path: Sequence[str], text: str) -> str:
    """What the reranker receives for one chunk (plan §6): "<title> — <section path>", a blank
    line, the section text. `section_path` is the chunk's own path, whose first element is the
    document title; the introduction (path of length one) has the title alone as header. The
    id, version and effective dates of the context header are not sent to the reranker."""
    section = " > ".join(section_path[1:])
    header = f"{title} — {section}" if section else title
    return header + _HEADER_SEPARATOR + text


def _sections(doc: KbDocument, line_count: int) -> list[_Section]:
    tokens = MarkdownIt("commonmark").enable("table").parse(doc.body)
    stack: list[tuple[int, str]] = [(1, doc.title)]
    sections = [_Section(path=(doc.title,), start=0, end=line_count, blocks=[])]
    for i, token in enumerate(tokens):
        if token.level != 0 or token.map is None:
            continue
        start, end = token.map
        if token.type != "heading_open":
            sections[-1].blocks.append(_Block(start=start, is_table=token.type == "table_open"))
            continue
        level = int(token.tag[1:])
        title = tokens[i + 1].content.strip()
        if level == 1 and title == doc.title:
            stack = [(1, doc.title)]
        else:
            # a heading closes every open heading of its own or a deeper level
            while len(stack) > 1 and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, title))
        sections[-1].end = start
        sections.append(
            _Section(path=tuple(t for _, t in stack), start=end, end=line_count, blocks=[])
        )
    return sections


def _parts(header: str, section: _Section, lines: list[str]) -> list[str]:
    """The texts of the chunks of one section (one, unless the section is over the limit)."""
    whole = "\n".join(lines[section.start : section.end]).strip()
    if not whole:
        return []
    if estimate_tokens(header + _HEADER_SEPARATOR + whole) <= MAX_CHUNK_TOKENS:
        return [whole]
    # Each block runs up to the start of the next one, so no source line is dropped.
    bounds = [b.start for b in section.blocks[1:]] + [section.end]
    first = section.start
    blocks: list[tuple[str, bool]] = []
    for block, end in zip(section.blocks, bounds, strict=True):
        text = "\n".join(lines[first:end]).strip()
        first = end
        if text:
            blocks.append((text, block.is_table))
    if len(blocks) <= 1:
        return [whole]

    def fits(texts: list[str]) -> bool:
        return estimate_tokens(_BLOCK_SEPARATOR.join(texts)) <= MAX_CHUNK_TOKENS

    parts: list[str] = []
    current: list[str] = []
    new_in_current = 0  # blocks of `current` that no earlier part holds
    for text, is_table in blocks:
        if new_in_current and not fits([*current, text]):
            parts.append(_BLOCK_SEPARATOR.join(current))
            overlap = current[-1]
            current = [overlap] if fits([overlap, text]) else []
            new_in_current = 0
        elif not new_in_current and current and not fits([*current, text]):
            current = []  # the repeated block alone leaves no room: drop it
        current.append(text)
        new_in_current += 1
        if is_table:
            parts.append(_BLOCK_SEPARATOR.join(current))
            current, new_in_current = [], 0
    if new_in_current:
        parts.append(_BLOCK_SEPARATOR.join(current))
    return parts


def chunk_document(doc: KbDocument) -> list[Chunk]:
    lines = doc.body.split("\n")
    chunks: list[Chunk] = []
    for section in _sections(doc, len(lines)):
        header = context_header(doc, section.path)
        for text in _parts(header, section, lines):
            content = header + _HEADER_SEPARATOR + text
            ordinal = len(chunks)
            chunks.append(
                Chunk(
                    doc_id=doc.doc_id,
                    version=doc.version,
                    chunk_id=f"{doc.doc_id}:{doc.version}:{ordinal:03d}",
                    ordinal=ordinal,
                    section_path=section.path,
                    heading=section.path[-1],
                    context_header=header,
                    text=text,
                    content=content,
                    token_estimate=estimate_tokens(content),
                    content_sha256=hashlib.sha256(content.encode("utf-8")).hexdigest(),
                )
            )
    return chunks


__all__ = [
    "MAX_CHUNK_TOKENS",
    "Chunk",
    "chunk_document",
    "context_header",
    "estimate_tokens",
    "rerank_text",
    "section_text",
]
