# ruff: noqa: PT018, RUF001
"""`guards.sender.verify_sender` (FR-ID-01): exact contact match AND aligned SPF/DKIM pass in the
topmost Authentication-Results of our own authserv-id. Every rule fails closed."""

from __future__ import annotations

import importlib
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

OURS = "mx.harborline.example"
ANNA = "anna.berg@nordhavn.example"
GOOD_AR = f"{OURS}; spf=pass smtp.mailfrom=nordhavn.example; dkim=pass header.d=nordhavn.example"


def _sender() -> Any:
    return importlib.import_module("guards.sender")


def contact(
    email: str = ANNA,
    *,
    verified: bool = True,
    contact_id: str = "C-10421-3",
    buyer: str = "B-10421",
) -> Any:
    return _sender().ContactInfo(
        contact_id=contact_id, buyer_id=buyer, email=email, verified=verified
    )


def verify(
    *,
    from_values: list[str] | None = None,
    ar: list[str] | None = None,
    contact_: Any = "default",
    authserv_id: str = OURS,
) -> Any:
    return _sender().verify_sender(
        from_values=from_values if from_values is not None else [f"Anna Berg <{ANNA}>"],
        auth_results_values=ar if ar is not None else [GOOD_AR],
        authserv_id=authserv_id,
        contact=contact() if contact_ == "default" else contact_,
    )


# --- the happy path ---------------------------------------------------------------------------
def test_verified_carries_contact_and_buyer() -> None:
    r = verify()
    assert r.verified is True
    assert r.address == ANNA
    assert (r.contact_id, r.buyer_id, r.matched_contact_id) == ("C-10421-3", "B-10421", "C-10421-3")
    assert r.reasons == ()
    assert (r.spf_aligned, r.dkim_aligned) == (True, True)


def test_models_are_frozen_and_forbid_extra_fields() -> None:
    r = verify()
    with pytest.raises(Exception):  # noqa: B017, PT011
        r.verified = False
    fields = r.model_dump()
    with pytest.raises(Exception):  # noqa: B017, PT011
        _sender().SenderIdentity(**fields, surprise=1)
    with pytest.raises(Exception):  # noqa: B017, PT011
        contact().email = "x@y.example"


# --- rule 1: the From header ------------------------------------------------------------------
def test_display_name_is_ignored() -> None:
    r = verify(from_values=[f'"{ANNA}" <attacker@evil.example>'], contact_=None)
    assert r.address == "attacker@evil.example"
    assert r.verified is False


def test_display_name_spoof_is_not_verified_even_with_anna_contact_passed() -> None:
    r = verify(from_values=[f'"{ANNA}" <attacker@evil.example>'])
    assert r.verified is False
    assert "contact_mismatch" in r.reasons
    assert "auth_not_aligned" in r.reasons  # nordhavn.example auth does not align with evil.example


def test_address_is_lower_cased() -> None:
    r = verify(from_values=["Anna Berg <Anna.Berg@Nordhavn.Example>"])
    assert r.address == ANNA
    assert r.verified is True


def test_bare_address_without_display_name() -> None:
    assert verify(from_values=[ANNA]).verified is True


def test_rfc2047_display_name_is_ignored() -> None:
    r = verify(from_values=[f"=?utf-8?q?Anna_B=C3=A9rg?= <{ANNA}>"])
    assert r.address == ANNA
    assert r.verified is True


@pytest.mark.parametrize(
    "from_values",
    [
        [],
        [f"{ANNA}", "other@nordhavn.example"],  # two From headers
        [f"{ANNA}", f"{ANNA}"],  # even the same address twice
        [f"{ANNA}, other@nordhavn.example"],  # two mailboxes
        ["Team: anna.berg@nordhavn.example, other@nordhavn.example;"],  # a group
        ["Undisclosed recipients:;"],  # empty group
        ["Anna Berg"],  # no address
        [""],
        ["<>"],
        ["not an address"],
    ],
)
def test_ambiguous_from_is_unverified(from_values: list[str]) -> None:
    r = verify(from_values=from_values)
    assert r.verified is False
    assert r.reasons[0] == "from_ambiguous"
    assert r.address == ""
    assert (r.contact_id, r.buyer_id) == (None, None)


# --- rule 2: which Authentication-Results header is trusted -----------------------------------
def test_no_authentication_results_at_all() -> None:
    r = verify(ar=[])
    assert r.verified is False
    assert "no_trusted_auth_results" in r.reasons
    assert (r.spf_aligned, r.dkim_aligned) == (False, False)


def test_only_foreign_authserv_ids_means_no_trusted_header() -> None:
    r = verify(ar=["mx.attacker.example; spf=pass smtp.mailfrom=nordhavn.example"])
    assert r.verified is False
    assert r.reasons == ("no_trusted_auth_results",)


def test_foreign_header_above_ours_failing_is_ignored_completely() -> None:
    r = verify(
        ar=[
            "mx.attacker.example; spf=pass smtp.mailfrom=nordhavn.example;"
            " dkim=pass header.d=nordhavn.example",
            f"{OURS}; spf=fail smtp.mailfrom=evil.example; dkim=none",
        ]
    )
    assert r.verified is False
    assert r.reasons == ("auth_not_aligned",)


def test_foreign_header_below_ours_passing_is_ignored() -> None:
    r = verify(
        ar=[
            f"{OURS}; spf=fail smtp.mailfrom=evil.example; dkim=none",
            "mx.attacker.example; spf=pass smtp.mailfrom=nordhavn.example",
        ]
    )
    assert r.verified is False


def test_only_the_topmost_trusted_header_counts() -> None:
    real_fail = f"{OURS}; spf=fail smtp.mailfrom=evil.example; dkim=fail header.d=evil.example"
    forged_pass = GOOD_AR
    r = verify(ar=[real_fail, forged_pass])
    assert r.verified is False
    assert r.reasons == ("auth_not_aligned",)
    assert (r.spf_aligned, r.dkim_aligned) == (False, False)


def test_topmost_trusted_pass_is_used_even_if_a_lower_one_fails() -> None:
    r = verify(ar=[GOOD_AR, f"{OURS}; spf=fail smtp.mailfrom=evil.example; dkim=none"])
    assert r.verified is True


def test_authserv_id_comparison_is_case_insensitive() -> None:
    r = verify(ar=[GOOD_AR.replace(OURS, OURS.upper())])
    assert r.verified is True


def test_authserv_id_must_match_exactly_not_by_suffix_or_prefix() -> None:
    for fake_id in (
        "evil.mx.harborline.example",
        "mx.harborline.example.evil.example",
        "harborline.example",
    ):
        r = verify(ar=[GOOD_AR.replace(OURS, fake_id)])
        assert r.verified is False, fake_id
        assert r.reasons == ("no_trusted_auth_results",)


def test_unparseable_topmost_trusted_header_fails_closed_despite_a_good_one_below() -> None:
    r = verify(ar=[f"{OURS} spf=pass broken (", GOOD_AR])
    assert r.verified is False
    assert "auth_results_unparseable" in r.reasons


def test_unparseable_foreign_header_is_just_ignored() -> None:
    assert verify(ar=["garbage (((", GOOD_AR]).verified is True


# --- rule 3: alignment ------------------------------------------------------------------------
def ar(*entries: str) -> list[str]:
    return [f"{OURS}; " + "; ".join(entries)]


def test_spf_aligned_alone_suffices() -> None:
    r = verify(ar=ar("spf=pass smtp.mailfrom=nordhavn.example", "dkim=none"))
    assert (r.verified, r.spf_aligned, r.dkim_aligned) == (True, True, False)


def test_dkim_aligned_alone_suffices() -> None:
    r = verify(
        ar=ar("spf=fail smtp.mailfrom=nordhavn.example", "dkim=pass header.d=nordhavn.example")
    )
    assert (r.verified, r.spf_aligned, r.dkim_aligned) == (True, False, True)


def test_spf_mailfrom_may_be_a_full_address() -> None:
    r = verify(ar=ar("spf=pass smtp.mailfrom=bounces@nordhavn.example"))
    assert r.spf_aligned is True and r.verified is True


def test_spf_pass_for_another_mailfrom_domain_is_not_aligned() -> None:
    r = verify(ar=ar("spf=pass smtp.mailfrom=evil.example"))
    assert (r.verified, r.spf_aligned) == (False, False)
    assert r.reasons == ("auth_not_aligned",)


def test_dkim_pass_for_another_domain_is_not_aligned() -> None:
    r = verify(ar=ar("dkim=pass header.d=evil.example"))
    assert (r.verified, r.dkim_aligned) == (False, False)
    assert r.reasons == ("auth_not_aligned",)


@pytest.mark.parametrize("sub", ["mail.nordhavn.example", "bounce.nordhavn.example"])
def test_a_subdomain_is_not_aligned_exact_domain_only(sub: str) -> None:
    r = verify(ar=ar(f"spf=pass smtp.mailfrom={sub}", f"dkim=pass header.d={sub}"))
    assert (r.verified, r.spf_aligned, r.dkim_aligned) == (False, False, False)


def test_a_parent_domain_is_not_aligned_either() -> None:
    r = verify(
        from_values=["Anna <anna.berg@mail.nordhavn.example>"],
        ar=ar("spf=pass smtp.mailfrom=nordhavn.example", "dkim=pass header.d=nordhavn.example"),
        contact_=contact("anna.berg@mail.nordhavn.example"),
    )
    assert r.verified is False


def test_lookalike_suffix_is_not_aligned() -> None:
    r = verify(ar=ar("spf=pass smtp.mailfrom=evilnordhavn.example"))
    assert r.verified is False


def test_domain_match_is_case_insensitive() -> None:
    r = verify(
        ar=ar("spf=pass smtp.mailfrom=NORDHAVN.Example", "dkim=pass header.d=Nordhavn.EXAMPLE")
    )
    assert (r.verified, r.spf_aligned, r.dkim_aligned) == (True, True, True)


def test_trailing_dot_is_ignored() -> None:
    r = verify(
        ar=ar("spf=pass smtp.mailfrom=nordhavn.example.", "dkim=pass header.d=nordhavn.example.")
    )
    assert (r.spf_aligned, r.dkim_aligned) == (True, True)


def test_dmarc_pass_alone_counts_for_nothing() -> None:
    r = verify(ar=ar("dmarc=pass header.from=nordhavn.example", "spf=none", "dkim=none"))
    assert r.verified is False
    assert r.reasons == ("auth_not_aligned",)


@pytest.mark.parametrize(
    "result", ["fail", "softfail", "neutral", "none", "temperror", "permerror"]
)
def test_only_pass_counts(result: str) -> None:
    r = verify(
        ar=ar(
            f"spf={result} smtp.mailfrom=nordhavn.example",
            f"dkim={result} header.d=nordhavn.example",
        )
    )
    assert r.verified is False


def test_a_second_dkim_entry_may_be_the_aligned_one() -> None:
    r = verify(ar=ar("dkim=pass header.d=relay.example", "dkim=pass header.d=nordhavn.example"))
    assert r.dkim_aligned is True and r.verified is True


def test_pass_for_the_wrong_domain_and_fail_for_the_right_one_is_not_aligned() -> None:
    r = verify(ar=ar("dkim=fail header.d=nordhavn.example", "dkim=pass header.d=evil.example"))
    assert r.dkim_aligned is False


def test_a_comment_cannot_forge_alignment() -> None:
    r = verify(ar=ar("spf=pass smtp.mailfrom=evil.example (smtp.mailfrom=nordhavn.example)"))
    assert r.spf_aligned is False


# --- rule 4: the contact ----------------------------------------------------------------------
def test_contact_not_found() -> None:
    r = verify(contact_=None)
    assert r.verified is False
    assert r.reasons == ("contact_not_found",)
    assert (r.contact_id, r.buyer_id, r.matched_contact_id) == (None, None, None)


def test_contact_for_another_email_is_a_mismatch() -> None:
    r = verify(contact_=contact("anna.larsen@nordhavn.example"))
    assert r.verified is False
    assert r.reasons == ("contact_mismatch",)
    assert r.contact_id is None and r.buyer_id is None


def test_contact_email_is_compared_case_insensitively() -> None:
    assert verify(contact_=contact("Anna.Berg@NORDHAVN.example")).verified is True


def test_unverified_contact_keeps_the_match_for_the_case_file_only() -> None:
    r = verify(contact_=contact(verified=False))
    assert r.verified is False
    assert r.reasons == ("contact_unverified",)
    assert r.matched_contact_id == "C-10421-3"
    assert (r.contact_id, r.buyer_id) == (None, None)
    assert (r.spf_aligned, r.dkim_aligned) == (True, True)


def test_all_applicable_reasons_are_reported_in_rule_order() -> None:
    r = verify(
        from_values=[ANNA],
        ar=["mx.attacker.example; spf=pass smtp.mailfrom=nordhavn.example"],
        contact_=contact("someone@else.example", verified=False),
    )
    assert r.reasons == ("no_trusted_auth_results", "contact_mismatch", "contact_unverified")
    r2 = verify(ar=ar("spf=fail smtp.mailfrom=evil.example"), contact_=None)
    assert r2.reasons == ("auth_not_aligned", "contact_not_found")
    r3 = verify(from_values=["a@x.example", "b@x.example"], ar=[], contact_=None)
    assert r3.reasons[0] == "from_ambiguous"
    assert "contact_not_found" in r3.reasons


# --- properties -------------------------------------------------------------------------------
_domains = st.sampled_from(
    ["nordhavn.example", "evil.example", "mail.nordhavn.example", "NORDHAVN.example", "x.example"]
)
_addr = st.builds(
    lambda local, dom: f"{local}@{dom}",
    st.sampled_from(["anna.berg", "mallory", "Anna.Berg"]),
    _domains,
)
_method = st.one_of(
    st.builds(
        lambda res, d, kind: (
            f"{kind}={res} " + ("smtp.mailfrom" if kind == "spf" else "header.d") + f"={d}"
        ),
        st.sampled_from(["pass", "fail", "none", "softfail"]),
        _domains,
        st.sampled_from(["spf", "dkim"]),
    ),
    st.just("dmarc=pass header.from=nordhavn.example"),
)
_foreign_ids = st.sampled_from(
    ["mx.attacker.example", "mail.google.example", "mx.harborline.example.evil.example", "x"]
)
_foreign_header = st.builds(
    lambda i, ms: f"{i}; " + "; ".join(ms), _foreign_ids, st.lists(_method, min_size=1, max_size=4)
)
_any_id = st.one_of(_foreign_ids, st.just(OURS), st.just(OURS.upper()))
_any_header = st.builds(
    lambda i, ms: f"{i}; " + "; ".join(ms), _any_id, st.lists(_method, min_size=0, max_size=4)
)
_contacts = st.one_of(
    st.none(),
    st.builds(
        lambda e, v: contact(e, verified=v),
        st.one_of(_addr, st.just(ANNA)),
        st.booleans(),
    ),
)
_from = st.lists(_addr.map(lambda a: f"X <{a}>"), min_size=0, max_size=2)


@given(_from, st.lists(_foreign_header, max_size=4), _contacts)
def test_property_without_our_authserv_id_never_verified(
    from_values: list[str], headers: list[str], c: Any
) -> None:
    assert verify(from_values=from_values, ar=headers, contact_=c).verified is False


@given(_from, st.lists(_any_header, max_size=4), _contacts)
def test_property_verified_implies_all_conditions(
    from_values: list[str], headers: list[str], c: Any
) -> None:
    r = verify(from_values=from_values, ar=headers, contact_=c)
    if r.verified:
        assert c is not None and c.verified
        assert c.email.lower() == r.address
        assert r.spf_aligned or r.dkim_aligned
        assert r.reasons == ()
        assert (r.contact_id, r.buyer_id) == (c.contact_id, c.buyer_id)
    else:
        assert r.reasons != ()


@given(_from, st.lists(_any_header, max_size=4), _contacts)
def test_property_ids_are_none_when_not_verified(
    from_values: list[str], headers: list[str], c: Any
) -> None:
    r = verify(from_values=from_values, ar=headers, contact_=c)
    if not r.verified:
        assert r.contact_id is None and r.buyer_id is None


# --- M3 gate round 2 (MINOR-c): the addr-spec is ASCII, otherwise fail closed ---------------------
KELVIN = "K"  # lower-cases to an ASCII "k"
NON_ASCII_DOMAINS = [
    f"{KELVIN}elvin.example",  # folds to kelvin.example
    "ınbox.example",  # dotless i
    "ｎordhavn.example",  # full-width n
    "bücher.example",  # an IDN in its Unicode form
]


def _ar_for(domain: str) -> str:
    return f"{OURS}; spf=pass smtp.mailfrom={domain}; dkim=pass header.d={domain}"


@pytest.mark.parametrize("domain", NON_ASCII_DOMAINS)
def test_sender_address_refuses_a_non_ascii_domain(domain: str) -> None:
    assert _sender().sender_address([f"Anna <anna.berg@{domain}>"]) is None
    assert _sender().sender_address([f"anna.berg@{domain}"]) is None


@pytest.mark.parametrize("domain", NON_ASCII_DOMAINS)
def test_non_ascii_domain_is_from_ambiguous_even_with_a_folded_contact_and_passes(
    domain: str,
) -> None:
    folded = f"anna.berg@{domain}".lower()
    r = verify(
        from_values=[f"Anna <anna.berg@{domain}>"],
        ar=[_ar_for(domain), _ar_for(domain.lower())],
        contact_=contact(folded),
    )
    assert r.verified is False
    assert r.reasons[0] == "from_ambiguous"
    assert r.address == ""
    assert (r.contact_id, r.buyer_id) == (None, None)


def test_kelvin_sign_does_not_fold_to_an_existing_ascii_contact() -> None:
    r = verify(
        from_values=[f"anna@{KELVIN}elvin.example"],
        ar=[_ar_for("kelvin.example")],
        contact_=contact("anna@kelvin.example"),
    )
    assert r.verified is False
    assert r.reasons[0] == "from_ambiguous"


def test_punycode_domain_is_plain_ascii_and_matched_exactly() -> None:
    dom = "xn--bcher-kva.example"
    addr = f"anna@{dom}"
    assert _sender().sender_address([addr]) == addr
    ok = verify(from_values=[addr], ar=[_ar_for(dom)], contact_=contact(addr))
    assert ok.verified is True
    wrong = verify(from_values=[addr], ar=[_ar_for("bcher.example")], contact_=contact(addr))
    assert wrong.verified is False
    assert "auth_not_aligned" in wrong.reasons


def test_unicode_form_of_an_idn_is_never_matched_against_the_punycode_contact() -> None:
    dom = "xn--bcher-kva.example"
    addr = f"anna@{dom}"
    other = verify(from_values=["anna@bücher.example"], ar=[_ar_for(dom)], contact_=contact(addr))
    assert other.verified is False
    assert other.reasons[0] == "from_ambiguous"


@pytest.mark.parametrize("local", ["anná", "Kelvin", "anı", "あ"])
def test_non_ascii_local_part_stays_refused(local: str) -> None:
    assert _sender().sender_address([f"{local}@nordhavn.example"]) is None
    r = verify(from_values=[f"{local}@nordhavn.example"], contact_=contact(ANNA))
    assert r.verified is False
    assert r.reasons[0] == "from_ambiguous"


def test_non_ascii_display_name_still_works() -> None:
    r = verify(from_values=[f"Anna Bérg K <{ANNA}>"])
    assert r.verified is True
    assert r.address == ANNA


_ascii_labels = st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789-", min_size=1, max_size=8)
_wild_domain = st.builds(
    lambda a, b: f"{a}.{b}",
    st.text(
        alphabet=st.characters(blacklist_categories=("Cs",), blacklist_characters='@<>"\\\r\n'),
        min_size=1,
        max_size=8,
    ),
    _ascii_labels,
)
_wild_addr = st.builds(
    lambda local, dom: f"{local}@{dom}", st.sampled_from(["anna", "A.B", "x"]), _wild_domain
)


@given(_wild_addr)
def test_property_accepted_sender_address_is_ascii_and_already_lower_case(addr: str) -> None:
    out = _sender().sender_address([addr])
    if out is not None:
        assert out.isascii()
        assert out == out.lower()


@given(_wild_addr, st.sampled_from(["", "Anna ", "=?utf-8?q?Anna_B=C3=A9rg?= "]))
def test_property_non_ascii_addr_spec_is_never_verified(addr: str, display: str) -> None:
    raw = f"{display}<{addr}>" if display else addr
    r = verify(
        from_values=[raw],
        ar=[_ar_for(addr.rpartition("@")[2]), _ar_for(addr.rpartition("@")[2].lower())],
        contact_=contact(addr.lower()),
    )
    if not addr.isascii():
        assert r.verified is False
