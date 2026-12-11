"""M1.1: data/licenses/check.py — license detection and a stable REPORT.md (no network)."""

from __future__ import annotations

from licenses.check import DatasetLicense, Source, detect_license, render_report

UCI_HTML = (
    '<a href="https://creativecommons.org/licenses/by/4.0/legalcode">'
    "Creative Commons Attribution 4.0 International</a>"
)
HF_CARD = "---\nlicense: cdla-sharing-1.0\ntask_categories:\n- text-classification\n---\n# Card\n"
HF_CARD_NC = "---\nlanguage:\n- en\nlicense: cc-by-nc-4.0\n---\n"
MIT = "MIT License\n\nCopyright (c) 2021 ASAPP Research\n\nPermission is hereby granted..."
UNKNOWN = "All rights reserved. Contact us for terms."


def test_detect_uci_cc_by() -> None:
    assert detect_license(UCI_HTML, kind="html") == "CC-BY-4.0"


def test_detect_hf_card_front_matter() -> None:
    assert detect_license(HF_CARD, kind="hf_card") == "CDLA-Sharing-1.0"
    assert detect_license(HF_CARD_NC, kind="hf_card") == "CC-BY-NC-4.0"


def test_detect_github_license_file() -> None:
    assert detect_license(MIT, kind="license_file") == "MIT"


def test_unknown_is_none() -> None:
    assert detect_license(UNKNOWN, kind="license_file") is None
    assert detect_license("no front matter", kind="hf_card") is None


def _result(sid: str, spdx: str | None, expected: str | None) -> DatasetLicense:
    src = Source(
        id=sid,
        name=f"Dataset {sid}",
        url=f"https://example.test/{sid}",
        kind="license_file",
        expected=expected,
    )
    return DatasetLicense(source=src, detected=spdx, sha256="ab" * 32, http_status=200)


def test_status_ok_verify_and_mismatch() -> None:
    assert _result("D1", "MIT", "MIT").status == "ok"
    assert _result("D2", "MIT", None).status == "verify"
    assert _result("D3", None, "MIT").status == "verify"
    assert _result("D4", "CC-BY-NC-4.0", "MIT").status == "mismatch"


def test_non_commercial_is_flagged() -> None:
    assert _result("D3", "CC-BY-NC-4.0", None).non_commercial
    assert not _result("D1", "CC-BY-4.0", None).non_commercial


def test_report_is_stable_and_sorted() -> None:
    results = [_result("D2", "MIT", "MIT"), _result("D1", "CC-BY-4.0", "CC-BY-4.0")]
    a = render_report(results)
    b = render_report(list(reversed(results)))
    assert a == b
    assert a.index("| D1 ") < a.index("| D2 ")
    assert "ab" * 32 in a


def test_report_has_no_timestamp() -> None:
    text = render_report([_result("D1", "MIT", "MIT")])
    assert "2026-" not in text  # reruns must not create diffs


def test_report_lists_items_to_verify() -> None:
    text = render_report([_result("D2", None, None), _result("D3", "CC-BY-NC-4.0", None)])
    assert "## Needs human verification" in text
    assert "D2" in text.split("## Needs human verification")[1]
    assert "non-commercial" in text.lower()
