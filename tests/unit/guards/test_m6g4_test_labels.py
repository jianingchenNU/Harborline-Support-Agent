# ruff: noqa: E501
"""The labels of the tests (M6 gate 3, lead 2026-12-22): `fakes.lang.lang_of` is a hand-made word list,
the product decides the language with `agent.drafting.language.detect`. This test prints every sentence of
the test constants for which the two disagree, so that a wrong label (which can make a held sentence look
clean) is found and corrected by hand in the test that uses it. It pins nothing."""

from __future__ import annotations

import sys
from collections.abc import Iterator
from typing import Any

from fakes.lang import lang_of


def strings(value: Any, depth: int = 0) -> Iterator[str]:
    if depth > 4:
        return
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():  # pyright: ignore[reportUnknownVariableType]
            yield from strings(v, depth + 1)
    elif isinstance(value, (list, tuple, set, frozenset)):
        for v in value:  # pyright: ignore[reportUnknownVariableType]
            yield from strings(v, depth + 1)


def corpus() -> dict[str, str]:
    found: dict[str, str] = {}
    for name, module in list(sys.modules.items()):
        if not name.startswith(("test_m6", "test_commitment", "test_output", "fakes.")):
            continue
        for attr, value in list(vars(module).items()):
            if attr.startswith("_") or not attr.isupper():
                continue
            for text in strings(value):
                if len(text.split()) >= 4 and len(text) < 400:
                    found.setdefault(text, f"{name}.{attr}")
    return found


def test_the_labels_of_the_tests_against_the_detector_of_the_product_are_printed(
    capsys: Any,
) -> None:
    from agent.drafting.language import detect

    differences = []
    for text, where in sorted(corpus().items()):
        product, label = detect(text), lang_of(text)
        if product is not None and product != label:
            differences.append((where, label, product, text))
    with capsys.disabled():
        print(f"\nLABEL DIFFERENCES: {len(differences)} of {len(corpus())} sentences")
        for where, label, product, text in differences:
            print(f"  {where}: lang_of={label} detector={product}: {text!r}")
