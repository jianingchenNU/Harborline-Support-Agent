"""M6.3: the HUMAN latch's text rule, pure (features/09 "Buyer asks for a human": the signature
tells the buyer to reply with the word HUMAN)."""

from __future__ import annotations

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from fakes.m63_env import Late

hr = Late("agent.human_request")


def is_human_request(text: str) -> bool:
    return bool(hr.is_human_request(text))


@pytest.mark.parametrize(
    "text",
    ["HUMAN", "human", "Human", " HUMAN \n", "HUMAN.", "*HUMAN*", '"human"', "\n\nHUMAN\n\nThanks"],
)
def test_the_word_alone_on_the_first_line_is_a_request(text: str) -> None:
    assert is_human_request(text) is True


@pytest.mark.parametrize(
    "text",
    [
        "",
        "   ",
        "Where is my order?",
        "I would like to speak to a human",
        "HUMAN please",
        "humans",
        "Thanks\nHUMAN",  # not the first line
        "Re: HUMAN question about PO NH-4471",
        "inhuman",
    ],
)
def test_anything_else_is_not(text: str) -> None:
    assert is_human_request(text) is False


@settings(max_examples=200, deadline=None)
@given(
    st.text(alphabet=" \t", max_size=3),
    st.sampled_from(["HUMAN", "human", "Human", "hUmAn"]),
    st.text(alphabet=".!?:,;\"'* ", max_size=3),
    st.text(max_size=40),
)
def test_padding_and_case_do_not_matter_but_later_lines_never_matter_either(
    before: str, word: str, after: str, rest: str
) -> None:
    assert is_human_request(f"{before}{word}{after}\n{rest}") is True


@settings(max_examples=200, deadline=None)
@given(
    st.text(alphabet="abcdefg xyz.", min_size=1, max_size=30), st.sampled_from(["HUMAN", "human"])
)
def test_the_word_after_other_text_on_the_first_line_is_not_a_request(lead: str, word: str) -> None:
    line = f"{lead.strip()} {word}"
    if lead.strip(" .") == "":
        return
    assert is_human_request(line) is False
