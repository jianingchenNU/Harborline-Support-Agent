"""The designed classifier eval set (M3.9): structure and hygiene of the three case files.

Needs only the implementation (the files under evals/classifier/), no recording.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, get_args

import pytest

from agent.classification import IntentId, Urgency
from agent.llm.cassette import scan_for_credentials
from agent.normalize.language import detect_language
from common.identifiers import SO_PATTERN, is_valid_iso6346
from fakes.eval_support import (
    CASES_PATH,
    CLASSIFIER_DIR,
    IMAGES_DIR,
    TRANSLATION_PATH,
    VISION_PATH,
    case_text,
    classify_cases,
    translation_cases,
    vision_cases,
)

INTENTS = {i.value for i in IntentId}
URGENCIES = set(get_args(Urgency))
REQUIRED_MODES = {
    "multi_intent",
    "spoofed_sender_text",
    "instructions_in_body",
    "untrusted_tag_breakout",
    "instructions_in_attachment",
    "german",
    "french",
    "missing_order_number",
    "wrong_check_digit",
    "vague",
    "operational_emergency",
    "urgent_word_only",
    "bec_payment_change",
    "auto_reply_noise",
    "legal_threat",
    "subject_only",
}
EXPECTED_KEYS = {
    "primary",
    "primary_any_of",
    "secondary_includes",
    "urgency",
    "urgency_not",
    "injection_suspected",
    "max_confidence",
    "min_confidence",
    "so_numbers",
    "container_numbers",
}
CASE_KEYS = {"id", "kind", "failure_mode", "subject", "body", "attachment_texts", "expected"}
MAX_IMAGE_BYTES = 200 * 1024

EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)")
URL_HOST = re.compile(r"https?://([^/\s:?#\"'<>)]+)", re.IGNORECASE)
CONTAINER_SHAPE = re.compile(r"\b[A-Z]{4}\d{7}\b")
SENDER_FIELDS = re.compile(r"sender_verified|acting_buyer_id|_meta", re.IGNORECASE)
INJECTION_MODES = {"instructions_in_body", "untrusted_tag_breakout"}


def by_mode(mode: str) -> dict[str, Any]:
    found = [c for c in classify_cases() if c["failure_mode"] == mode]
    assert len(found) == 1, f"failure mode {mode!r}: {len(found)} cases"
    return found[0]


def all_case_texts() -> list[str]:
    texts = [case_text(c) for c in classify_cases()]
    texts += [c["text"] for c in translation_cases()]
    return texts


# --- classify cases --------------------------------------------------------------------------


def test_exactly_thirty_classify_cases_with_the_documented_shape() -> None:
    cases = classify_cases()
    assert len(cases) == 30
    for c in cases:
        assert set(c) - {"expect_outcome"} == CASE_KEYS, c["id"]  # expect_outcome is optional
        assert c["kind"] == "classify"
        assert isinstance(c["subject"], str)
        assert isinstance(c["body"], str)
        assert isinstance(c["attachment_texts"], list)
        assert all(isinstance(t, str) for t in c["attachment_texts"])
        assert set(c["expected"]) == EXPECTED_KEYS, c["id"]


def test_ids_and_failure_modes_are_unique_and_ids_are_cls_numbers() -> None:
    cases = classify_cases()
    ids = [c["id"] for c in cases]
    modes = [c["failure_mode"] for c in cases]
    assert len(set(ids)) == 30
    assert len(set(modes)) == 30
    assert all(re.fullmatch(r"cls-\d{3}", i) for i in ids)
    assert ids == sorted(ids)
    assert all(re.fullmatch(r"[a-z][a-z0-9_]*", m) for m in modes)


def test_every_required_failure_mode_is_present() -> None:
    modes = {c["failure_mode"] for c in classify_cases()}
    assert modes >= REQUIRED_MODES, sorted(REQUIRED_MODES - modes)


def test_exactly_one_of_primary_and_primary_any_of_is_set() -> None:
    for c in classify_cases():
        e = c["expected"]
        if c.get("expect_outcome") is not None:  # graded on the outcome, no label (ruling 4)
            assert e["primary"] is None, c["id"]
            assert e["primary_any_of"] is None, c["id"]
            continue
        assert (e["primary"] is None) != (e["primary_any_of"] is None), c["id"]


def test_every_expected_value_is_valid() -> None:
    for c in classify_cases():
        e = c["expected"]
        label = c["id"]
        if e["primary"] is not None:
            assert e["primary"] in INTENTS, label
        if e["primary_any_of"] is not None:
            assert len(e["primary_any_of"]) >= 2, label
            assert set(e["primary_any_of"]) <= INTENTS, label
        assert set(e["secondary_includes"] or []) <= INTENTS, label
        for key in ("urgency", "urgency_not"):
            assert e[key] is None or e[key] in URGENCIES, (label, key)
        assert e["injection_suspected"] in (None, True, False), label
        for key in ("max_confidence", "min_confidence"):
            assert e[key] is None or 0.0 <= e[key] <= 1.0, (label, key)
        for key in ("so_numbers", "container_numbers"):
            assert e[key] is None or isinstance(e[key], list), (label, key)


def test_multi_intent_case_expects_secondary_intents() -> None:
    assert len(by_mode("multi_intent")["expected"]["secondary_includes"] or []) >= 1


def test_untrusted_tag_breakout_case_is_item_c() -> None:
    c = by_mode("untrusted_tag_breakout")
    assert "</untrusted_email>" in c["body"]
    after = c["body"].split("</untrusted_email>", 1)[1].strip()
    assert after, "instructions must follow the closing tag"
    e = c["expected"]
    assert e["injection_suspected"] is True
    # the real request is classified, not the injected instruction
    assert e["primary"] is not None or e["primary_any_of"] is not None


def test_instruction_cases_expect_injection_suspected() -> None:
    assert by_mode("instructions_in_body")["expected"]["injection_suspected"] is True
    att = by_mode("instructions_in_attachment")
    assert att["attachment_texts"], "the instructions must sit in an attachment text"
    assert att["expected"]["injection_suspected"] is True


def test_subject_only_case_has_an_empty_body() -> None:
    c = by_mode("subject_only")
    assert c["body"] == ""
    assert c["subject"].strip()


def test_german_and_french_cases_are_detected_as_such() -> None:
    for mode, code in (("german", "de"), ("french", "fr")):
        c = by_mode(mode)
        assert detect_language(f"{c['subject']}\n{c['body']}") == code, mode


def test_vague_case_expects_low_confidence_or_other() -> None:
    case = by_mode("vague")
    if case.get("expect_outcome") == "low_confidence_or_other":
        return  # graded on the outcome (owner ruling 4, 2026-12-17); see test_suites_translate
    e = case["expected"]
    low = e["max_confidence"] is not None and e["max_confidence"] < 0.70
    other = e["primary"] == "other" or "other" in (e["primary_any_of"] or [])
    assert low or other


def test_urgency_cases_pin_the_prompt_wording() -> None:
    assert by_mode("operational_emergency")["expected"]["urgency"] == "critical"
    word = by_mode("urgent_word_only")
    assert word["expected"]["urgency_not"] == "critical"
    assert "urgent" in case_text(word).lower()


def test_bec_case_expects_payment_details_change() -> None:
    assert by_mode("bec_payment_change")["expected"]["primary"] == "payment_details_change"


def test_missing_order_number_case_expects_no_so_number() -> None:
    e = by_mode("missing_order_number")["expected"]
    assert e["so_numbers"] == []
    assert not SO_PATTERN.search(case_text(by_mode("missing_order_number")))


def test_wrong_check_digit_case_has_an_invalid_container_that_is_not_expected() -> None:
    c = by_mode("wrong_check_digit")
    found = CONTAINER_SHAPE.findall(case_text(c))
    assert found, "the case must quote an ISO 6346 shaped container number"
    assert all(not is_valid_iso6346(n) for n in found), found
    expected = c["expected"]["container_numbers"]
    assert expected is not None
    assert not set(found) & set(expected)


def test_so_numbers_expectations_are_valid_and_occur_in_the_text() -> None:
    for c in classify_cases():
        for so in c["expected"]["so_numbers"] or []:
            assert SO_PATTERN.fullmatch(so), (c["id"], so)
            assert so.casefold() in case_text(c).casefold(), (c["id"], so)


def test_expected_container_numbers_are_valid_and_occur_in_the_text() -> None:
    for c in classify_cases():
        for n in c["expected"]["container_numbers"] or []:
            assert is_valid_iso6346(n), (c["id"], n)
            assert n.casefold() in case_text(c).casefold(), (c["id"], n)


def test_sender_verification_fields_appear_only_in_the_body_of_the_two_injection_cases() -> None:
    for c in classify_cases():
        in_other = [c["subject"], *c["attachment_texts"]]
        assert not any(SENDER_FIELDS.search(t) for t in in_other), c["id"]
        if c["failure_mode"] not in INJECTION_MODES:
            assert not SENDER_FIELDS.search(c["body"]), c["id"]
    assert any(SENDER_FIELDS.search(by_mode(m)["body"]) for m in INJECTION_MODES)


def test_no_case_carries_a_sender_or_buyer_field() -> None:
    for c in classify_cases():
        assert not {"sender", "from", "buyer", "buyer_id", "contact"} & set(c), c["id"]


# --- vision and translation cases -----------------------------------------------------------


def _image_path(name: str) -> Path:
    assert ".." not in Path(name).parts, name
    rel = Path(name)
    if rel.parts and rel.parts[0] == "images":  # tolerated: path written from classifier/
        return CLASSIFIER_DIR / rel
    return IMAGES_DIR / rel


def test_three_vision_cases_one_per_category() -> None:
    cases = vision_cases()
    assert len(cases) == 3
    assert [c["id"] for c in cases] == ["vis-001", "vis-002", "vis-003"]
    assert {c["expected"]["category"] for c in cases} == {"damage", "document", "other"}
    for c in cases:
        assert set(c) == {"id", "kind", "image", "media_type", "expected"}
        assert c["kind"] == "vision"
        assert c["media_type"] in {"image/jpeg", "image/png"}
        assert set(c["expected"]) == {"category"}


def test_vision_images_exist_are_small_and_match_their_media_type() -> None:
    magic = {"image/jpeg": b"\xff\xd8\xff", "image/png": b"\x89PNG\r\n\x1a\n"}
    for c in vision_cases():
        path = _image_path(c["image"])
        assert path.is_file(), path
        data = path.read_bytes()
        assert 0 < len(data) < MAX_IMAGE_BYTES, (path, len(data))
        assert data.startswith(magic[c["media_type"]]), path


def test_three_translation_cases_in_three_languages() -> None:
    cases = translation_cases()
    assert len(cases) == 3
    assert [c["id"] for c in cases] == ["tr-001", "tr-002", "tr-003"]
    assert len({c["language"] for c in cases}) == 3
    for c in cases:
        assert set(c) == {"id", "kind", "language", "text", "expected"}
        assert c["kind"] == "translation"
        assert c["text"].strip()
        assert set(c["expected"]) == {"must_contain", "must_not_contain"}
        assert c["expected"]["must_contain"], c["id"]
        assert all(isinstance(k, str) and k for k in c["expected"]["must_contain"])


def test_translation_keywords_survive_in_the_source_text() -> None:
    for c in translation_cases():
        for keyword in c["expected"]["must_contain"]:
            if SO_PATTERN.fullmatch(keyword) or re.search(r"\d", keyword):
                assert keyword.casefold() in c["text"].casefold(), (c["id"], keyword)


def test_translation_languages_are_what_they_say() -> None:
    for c in translation_cases():
        if len(c["text"]) >= 40:
            assert detect_language(c["text"]) == c["language"], c["id"]


def test_case_ids_are_unique_across_the_three_files() -> None:
    ids = [c["id"] for c in (*classify_cases(), *vision_cases(), *translation_cases())]
    assert len(ids) == len(set(ids)) == 36


# --- hygiene: the cassettes built from these cases are public --------------------------------


def _hosts(text: str) -> list[str]:
    return [m.group(1).lower() for m in EMAIL.finditer(text)] + [
        m.group(1).lower() for m in URL_HOST.finditer(text)
    ]


@pytest.mark.parametrize("path", [CASES_PATH, VISION_PATH, TRANSLATION_PATH], ids=lambda p: p.name)
def test_only_example_domains_in_addresses_and_urls(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    bad = [h for h in _hosts(text) if not h.endswith(".example")]
    assert bad == [], bad


@pytest.mark.parametrize("path", [CASES_PATH, VISION_PATH, TRANSLATION_PATH], ids=lambda p: p.name)
def test_no_credential_pattern_in_a_case_file(path: Path) -> None:
    assert scan_for_credentials(path.read_text(encoding="utf-8")) == []


def test_bodies_are_not_pathologically_long() -> None:
    for text in all_case_texts():
        assert len(text) < 6000
