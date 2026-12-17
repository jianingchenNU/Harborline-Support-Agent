# ruff: noqa: PT018
"""HTML→text and quote/signature stripping (pure functions)."""

from __future__ import annotations

from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from fakes.agent_api import agent_module

text_mod: Any = agent_module("normalize.text")
html_to_text = text_mod.html_to_text
strip = text_mod.strip_quotes_and_signature


# --- html_to_text -----------------------------------------------------------------------
def _lines(s: str) -> list[str]:
    return [ln.strip() for ln in s.splitlines() if ln.strip()]


def test_block_elements_become_separate_lines() -> None:
    out = html_to_text("<div>Hello</div><p>World</p><ul><li>one</li><li>two</li></ul>")
    assert _lines(out) == ["Hello", "World", "one", "two"]


def test_br_is_a_newline() -> None:
    assert _lines(html_to_text("Line one<br>Line two<br/>Line three")) == [
        "Line one",
        "Line two",
        "Line three",
    ]


def test_script_and_style_content_is_dropped() -> None:
    html = (
        "<html><head><style>p { color: red }</style></head><body>"
        "<script>alert('boom')</script><p>Visible</p></body></html>"
    )
    out = html_to_text(html)
    assert "Visible" in out
    assert "alert" not in out and "color" not in out and "boom" not in out


def test_link_text_is_kept() -> None:
    out = html_to_text('<p>Track at <a href="https://track.example/x">this page</a>.</p>')
    assert "Track at this page." in out


def test_entities_are_decoded() -> None:
    out = html_to_text("<p>Tom &amp; Jerry &lt;b&gt; &euro;5 &#8364;6&nbsp;ok</p>")
    assert "Tom & Jerry <b> €5 €6" in out


def test_plain_text_passes_through() -> None:
    assert html_to_text("no markup here").strip() == "no markup here"


# --- strip_quotes_and_signature ---------------------------------------------------------
NEWEST = "Thanks, please ship on Monday."


@pytest.mark.parametrize(
    "text",
    [
        # English
        f"{NEWEST}\n\nOn Tue, 15 Dec 2026 at 10:00, Anna <a@x.example> wrote:\n> old\n> older\n",
        # header wrapped over two lines (common in mail clients)
        f"{NEWEST}\n\nOn Tue, 15 Dec 2026 at 10:00, Anna Berg\n<a@x.example> wrote:\n> old\n",
        # German
        f"{NEWEST}\n\nAm 15.12.2026 um 10:00 schrieb Anna Berg <a@x.example>:\n> alt\n> älter\n",
        # French
        f"{NEWEST}\n\nLe 15 déc. 2026 à 10:00, Anna Berg <a@x.example> a écrit :\n> ancien\n",
        # Outlook with separator line
        f"{NEWEST}\n\n-----Original Message-----\nFrom: Anna Berg\nSent: Tuesday, December 15,"
        " 2026 10:00 AM\nTo: Support\nSubject: RE: PO\n\nold text\n",
        # Outlook header block without a separator line
        f"{NEWEST}\n\nFrom: Anna Berg <a@x.example>\nSent: Tuesday, December 15, 2026 10:00 AM\n"
        "To: Support\nSubject: RE: PO\n\nold text\n",
        # signature delimiter
        f"{NEWEST}\n\n-- \nAnna Berg\nNordhavn Interiors ApS\n",
        # quoted lines at the end, any depth, with and without a space after the marker
        f"{NEWEST}\n\n> quoted\n>> deeper\n> > also deeper\n>>>> deepest\n",
        # CRLF line ends
        f"{NEWEST}\r\n\r\n> quoted\r\n",
    ],
    ids=["en", "en-wrapped", "de", "fr", "outlook-sep", "outlook-block", "sig", "gt", "crlf"],
)
def test_only_the_newest_message_remains(text: str) -> None:
    assert strip(text).strip() == NEWEST


def test_interleaved_quote_lines_are_removed_but_the_answers_stay() -> None:
    text = "> Where is it?\nIn transit.\n> And the invoice?\nSent yesterday.\n"
    out = strip(text)
    assert _lines(out) == ["In transit.", "Sent yesterday."]


def test_text_without_quotes_is_returned_unchanged_apart_from_surrounding_whitespace() -> None:
    text = "Hello,\n\nLine two.\n  indented line\n2 > 1 is true, and a -- b stays.\n\nBye"
    assert strip(f"\n\n  {text}\n\n") == text
    assert strip(text) == text


def test_quote_only_message_does_not_crash() -> None:
    assert strip("> only\n> quotes\n").strip() == ""
    assert strip("") == ""


LINES = st.one_of(
    st.sampled_from(
        [
            "Hello",
            "",
            "> quoted",
            ">> deeper",
            "> > spaced",
            "text > in the middle",
            "On Mon, 14 Dec 2026, Anna <a@x.example> wrote:",
            "Am 14.12.2026 schrieb Anna <a@x.example>:",
            "-----Original Message-----",
            "From: Anna",
            "Sent: Monday",
            "-- ",
            "--",
            "Anna Berg",
        ]
    ),
    st.text(
        alphabet=st.characters(
            blacklist_categories=("Cs",),
            blacklist_characters="\r\n\x0b\x0c\x1c\x1d\x1e\x85" + chr(0x2028) + chr(0x2029),
        ),
        max_size=20,
    ),
)


@settings(max_examples=300, deadline=None)
@given(st.lists(LINES, max_size=15).map("\n".join))
def test_property_never_longer_and_never_a_quoted_line(text: str) -> None:
    out = strip(text)
    assert len(out) <= len(text)
    assert not any(line.startswith(">") for line in out.split("\n"))
