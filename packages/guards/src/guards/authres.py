"""Parser for `Authentication-Results` header values (RFC 8601 §2.2).

    authserv-id [version] ( ";" "none" / 1*( ";" method [ "/" version ] "=" result
        [ "reason" "=" value ] *( ptype "." property "=" pvalue ) ) )

Comments (parentheses, nested, with backslash escapes) are removed before interpretation; values
may be quoted strings; folding whitespace is whitespace. The parser is hand-written (no
maintained library exists, researcher 2026-12-16) and fails closed: anything it cannot read with
confidence gives `None`, never an exception and never a partial result. Stricter than the RFC on
purpose: an unquoted `=` inside a value, a repeated property within one method, an unknown
version and control characters are all refused.
"""

from __future__ import annotations

from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict

_WSP = " \t\r\n"
_SPECIALS = '();="\\'
_ID_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789.-_")
_KEYWORD_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789-")
_PROPERTY_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789-_.")
_SUPPORTED_VERSION = "1"
NONE = "none"
REASON = "reason"


class MethodResult(BaseModel):
    """One `method=result` entry with its `ptype.property=value` pairs (keys lower-cased)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    method: str
    result: str
    reason: str | None = None
    properties: dict[str, str] = {}


class AuthResults(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    authserv_id: str  # lower-cased
    version: int | None = None
    results: tuple[MethodResult, ...] = ()


class _Unparseable(Exception):
    pass


@dataclass(frozen=True)
class _Token:
    kind: str  # "atom" | "quoted" | ";" | "="
    text: str


def _skip_comment(value: str, start: int) -> int:
    """Index after the comment that opens at `start` (nested comments, backslash escapes)."""
    depth, i, n = 0, start, len(value)
    while i < n:
        ch = value[i]
        if ch == "\\":
            i += 2
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    raise _Unparseable


def _read_quoted(value: str, start: int) -> tuple[str, int]:
    """Content of the quoted string that opens at `start`, and the index after it."""
    out: list[str] = []
    i, n = start + 1, len(value)
    while i < n:
        ch = value[i]
        if ch == "\\":
            if i + 1 >= n:
                break
            out.append(value[i + 1])
            i += 2
            continue
        if ch == '"':
            return "".join(out), i + 1
        if ch not in "\r\n":  # folding inside a quoted string
            out.append(ch)
        i += 1
    raise _Unparseable


def _tokens(value: str) -> list[_Token]:
    tokens: list[_Token] = []
    i, n = 0, len(value)
    while i < n:
        ch = value[i]
        if ch in _WSP:
            i += 1
        elif ch == "(":
            i = _skip_comment(value, i)
        elif ch == '"':
            text, i = _read_quoted(value, i)
            tokens.append(_Token("quoted", text))
        elif ch in ";=":
            tokens.append(_Token(ch, ch))
            i += 1
        elif ch in ")\\" or ch < " " or ch == "\x7f":
            raise _Unparseable  # unbalanced parenthesis, stray backslash, control character
        else:
            start = i
            while i < n and value[i] not in _WSP and value[i] not in _SPECIALS:
                if value[i] < " " or value[i] == "\x7f":
                    raise _Unparseable
                i += 1
            tokens.append(_Token("atom", value[start:i]))
    return tokens


def _all_in(text: str, allowed: frozenset[str]) -> bool:
    return bool(text) and all(ch in allowed for ch in text)


def _keyword(token: _Token | None) -> str:
    if token is None or token.kind != "atom":
        raise _Unparseable
    word = token.text.lower()
    if not _all_in(word, _KEYWORD_CHARS):
        raise _Unparseable
    return word


def _value(token: _Token | None) -> str:
    if token is None or token.kind not in ("atom", "quoted") or not token.text:
        raise _Unparseable
    return token.text


def _method(token: _Token | None) -> str:
    """`method` or `method/version` (only version 1 is known)."""
    if token is None or token.kind != "atom":
        raise _Unparseable
    name, slash, version = token.text.partition("/")
    if slash and version != _SUPPORTED_VERSION:
        raise _Unparseable
    return _keyword(_Token("atom", name))


def _resinfo(section: list[_Token]) -> MethodResult:
    def at(index: int) -> _Token | None:
        return section[index] if index < len(section) else None

    def expect_equals(index: int) -> None:
        token = at(index)
        if token is None or token.kind != "=":
            raise _Unparseable

    method = _method(at(0))
    expect_equals(1)
    result = _keyword(at(2))
    reason: str | None = None
    properties: dict[str, str] = {}
    i = 3
    while i < len(section):
        key_token = section[i]
        if key_token.kind != "atom":
            raise _Unparseable
        key = key_token.text.lower()
        expect_equals(i + 1)
        value = _value(at(i + 2))
        if key == REASON:
            if reason is not None or properties:  # once, directly after the result
                raise _Unparseable
            reason = value
        else:
            ptype, dot, prop = key.partition(".")
            if not dot or not _all_in(ptype, _KEYWORD_CHARS) or not _all_in(prop, _PROPERTY_CHARS):
                raise _Unparseable
            if key in properties:
                raise _Unparseable
            properties[key] = value
        i += 3
    return MethodResult(method=method, result=result, reason=reason, properties=properties)


def _split(tokens: list[_Token]) -> list[list[_Token]]:
    sections: list[list[_Token]] = [[]]
    for token in tokens:
        if token.kind == ";":
            sections.append([])
        else:
            sections[-1].append(token)
    return sections


def _parse(value: str) -> AuthResults:
    head, *sections = _split(_tokens(value))
    if not head or head[0].kind not in ("atom", "quoted"):
        raise _Unparseable
    authserv_id = head[0].text.lower()
    if not _all_in(authserv_id, _ID_CHARS):
        raise _Unparseable
    version: int | None = None
    if len(head) == 2 and head[1].kind == "atom" and head[1].text == _SUPPORTED_VERSION:
        version = 1
    elif len(head) != 1:
        raise _Unparseable
    if sections and not sections[-1]:  # one trailing ";" is harmless
        sections.pop()
    if not sections:
        raise _Unparseable
    if len(sections) == 1 and len(sections[0]) == 1:
        only = sections[0][0]
        if only.kind == "atom" and only.text.lower() == NONE:
            return AuthResults(authserv_id=authserv_id, version=version, results=())
    return AuthResults(
        authserv_id=authserv_id,
        version=version,
        results=tuple(_resinfo(section) for section in sections),
    )


def parse_authentication_results(value: str) -> AuthResults | None:
    """The parsed header value, or None when it cannot be read with confidence."""
    try:
        return _parse(value)
    except _Unparseable:
        return None


def claimed_authserv_id(value: str) -> str | None:
    """The authserv-id a header value starts with (after whitespace and comments), lower-cased,
    even when the rest does not parse. Lets the caller fail closed on a broken header that claims
    to be its own instead of skipping it."""
    i, n = 0, len(value)
    try:
        while i < n:
            ch = value[i]
            if ch in _WSP:
                i += 1
            elif ch == "(":
                i = _skip_comment(value, i)
            elif ch == '"':
                return _read_quoted(value, i)[0].lower() or None
            else:
                break
    except _Unparseable:
        return None
    start = i
    while i < n and value[i] not in _WSP and value[i] not in _SPECIALS:
        i += 1
    return value[start:i].lower() or None


__all__ = ["AuthResults", "MethodResult", "claimed_authserv_id", "parse_authentication_results"]
