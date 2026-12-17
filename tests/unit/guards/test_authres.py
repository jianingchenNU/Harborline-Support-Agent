# ruff: noqa: PT018
"""RFC 8601 `Authentication-Results` parser (`guards.authres`, M3.3): own parser, fail closed."""

from __future__ import annotations

import importlib
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

ID = "mx.harborline.example"


def parse(value: str) -> Any:
    return importlib.import_module("guards.authres").parse_authentication_results(value)


def methods(parsed: Any) -> list[tuple[str, str]]:
    return [(r.method, r.result) for r in parsed.results]


def test_single_line_header() -> None:
    p = parse(f"{ID}; spf=pass smtp.mailfrom=nordhavn.example; dkim=pass header.d=nordhavn.example")
    assert p is not None
    assert p.authserv_id == ID
    assert p.version is None
    assert methods(p) == [("spf", "pass"), ("dkim", "pass")]
    assert p.results[0].properties == {"smtp.mailfrom": "nordhavn.example"}
    assert p.results[1].properties == {"header.d": "nordhavn.example"}
    assert p.results[0].reason is None


def test_folded_header() -> None:
    value = (
        f"{ID};\r\n"
        "\tspf=pass smtp.mailfrom=nordhavn.example;\r\n"
        "  dkim=pass\r\n   header.d=nordhavn.example header.i=@nordhavn.example"
    )
    p = parse(value)
    assert p is not None
    assert methods(p) == [("spf", "pass"), ("dkim", "pass")]
    assert p.results[1].properties == {
        "header.d": "nordhavn.example",
        "header.i": "@nordhavn.example",
    }


def test_version_after_the_authserv_id() -> None:
    p = parse(f"{ID} 1; spf=pass smtp.mailfrom=nordhavn.example")
    assert p is not None
    assert (p.authserv_id, p.version) == (ID, 1)
    assert methods(p) == [("spf", "pass")]


def test_none() -> None:
    p = parse(f"{ID}; none")
    assert p is not None
    assert p.authserv_id == ID
    assert p.results == ()


def test_authserv_id_is_lower_cased() -> None:
    p = parse("MX.Harborline.Example; spf=pass smtp.mailfrom=a.example")
    assert p is not None and p.authserv_id == ID


@pytest.mark.parametrize(
    "value",
    [
        f"{ID} (internal gateway); spf=pass smtp.mailfrom=nordhavn.example",
        f"{ID}; spf=pass (sender is nordhavn.example) smtp.mailfrom=nordhavn.example",
        f"{ID}; spf=pass smtp.mailfrom=nordhavn.example (domain of anna); "
        "dkim=pass header.d=nordhavn.example",
        f"{ID}; (leading comment) spf=pass smtp.mailfrom=nordhavn.example",
        f"{ID}; spf (nested (comment) here)=pass smtp.mailfrom=nordhavn.example",
    ],
)
def test_comments_are_removed_before_interpretation(value: str) -> None:
    p = parse(value)
    assert p is not None
    assert p.results[0].method == "spf" and p.results[0].result == "pass"
    assert p.results[0].properties == {"smtp.mailfrom": "nordhavn.example"}


def test_a_comment_cannot_hide_or_fake_a_result() -> None:
    p = parse(
        f"{ID}; spf=fail (spf=pass smtp.mailfrom=nordhavn.example) smtp.mailfrom=evil.example"
    )
    assert p is not None
    assert methods(p) == [("spf", "fail")]
    assert p.results[0].properties == {"smtp.mailfrom": "evil.example"}


def test_quoted_values() -> None:
    p = parse(f'{ID}; dkim=pass header.d="nordhavn.example" header.i="@nordhavn.example"')
    assert p is not None
    assert p.results[0].properties["header.d"] == "nordhavn.example"
    assert p.results[0].properties["header.i"] == "@nordhavn.example"


def test_quoted_value_with_semicolon_does_not_split() -> None:
    p = parse(f'{ID}; spf=fail smtp.mailfrom="a;b@evil.example"; dkim=none')
    assert p is not None
    assert methods(p) == [("spf", "fail"), ("dkim", "none")]
    assert p.results[0].properties["smtp.mailfrom"] == "a;b@evil.example"


def test_reason_is_kept() -> None:
    p = parse(f'{ID}; dkim=fail reason="signature verification failed" header.d=nordhavn.example')
    assert p is not None
    assert methods(p) == [("dkim", "fail")]
    assert p.results[0].reason == "signature verification failed"
    assert p.results[0].properties == {"header.d": "nordhavn.example"}


def test_two_dkim_entries_are_kept_in_order() -> None:
    p = parse(
        f"{ID}; dkim=fail header.d=evil.example; dkim=pass header.d=nordhavn.example;"
        " spf=pass smtp.mailfrom=nordhavn.example"
    )
    assert p is not None
    assert methods(p) == [("dkim", "fail"), ("dkim", "pass"), ("spf", "pass")]
    assert p.results[0].properties["header.d"] == "evil.example"
    assert p.results[1].properties["header.d"] == "nordhavn.example"


def test_method_and_result_are_lower_cased_and_property_keys_normalised() -> None:
    p = parse(f"{ID}; SPF=PASS SMTP.MailFrom=Nordhavn.Example; DKIM=Pass Header.D=nordhavn.example")
    assert p is not None
    assert methods(p) == [("spf", "pass"), ("dkim", "pass")]
    assert set(p.results[0].properties) == {"smtp.mailfrom"}
    assert set(p.results[1].properties) == {"header.d"}


def test_dmarc_entry() -> None:
    p = parse(f"{ID}; dmarc=pass header.from=nordhavn.example; spf=pass smtp.mailfrom=a.example")
    assert p is not None
    assert methods(p) == [("dmarc", "pass"), ("spf", "pass")]
    assert p.results[0].properties == {"header.from": "nordhavn.example"}


def test_parsed_models_are_frozen() -> None:
    p = parse(f"{ID}; spf=pass smtp.mailfrom=a.example")
    assert p is not None
    with pytest.raises(Exception):  # noqa: B017, PT011 (pydantic ValidationError)
        p.authserv_id = "other"
    with pytest.raises(Exception):  # noqa: B017, PT011
        p.results[0].result = "fail"


@pytest.mark.parametrize(
    "value",
    [
        "",
        "   ",
        ";",
        "; spf=pass smtp.mailfrom=a.example",  # no authserv-id
        f"{ID} spf=pass smtp.mailfrom=a.example",  # missing semicolon after the id
        "just some garbage text",
        f"{ID}; spf",  # method without result
        f"{ID}; =pass",
        f"{ID}; spf=pass smtp.mailfrom=a.example (unbalanced",
        f"{ID}; spf=pass smtp.mailfrom=a.example) extra",
        f'{ID}; dkim=pass header.d="nordhavn.example',
        f"{ID}; spf=pass smtp.mailfrom",  # property without value
        "\x00\x01\x02",
    ],
)
def test_unparseable_values_give_none(value: str) -> None:
    assert parse(value) is None


@given(st.text())
def test_the_parser_never_raises(value: str) -> None:
    result = parse(value)
    assert result is None or result.authserv_id == result.authserv_id.lower()


@given(
    st.lists(
        st.sampled_from(
            ["(", ")", '"', ";", "=", " ", "spf", "pass", "dkim", "mx.a.example", "\\"]
        ),
        max_size=30,
    ).map("".join)
)
def test_the_parser_never_raises_on_structural_noise(value: str) -> None:
    parse(value)
