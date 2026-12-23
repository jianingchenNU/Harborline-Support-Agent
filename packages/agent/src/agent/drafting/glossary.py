"""The glossary terms a reply never translates (m6-plan "Glossary terms are protected").

The list is `kb/glossary.yaml`; the worker image carries the package only, so the package holds
a copy (`agent/drafting/glossary.yaml`) and a test keeps the two equal.
"""

from __future__ import annotations

from functools import cache
from importlib import resources
from typing import Any, cast

import yaml


@cache
def protected_terms() -> tuple[str, ...]:
    raw = resources.files("agent").joinpath("drafting", "glossary.yaml").read_text("utf-8")
    data = cast(dict[str, Any], yaml.safe_load(raw))
    return tuple(str(t) for t in cast(list[object], data["never_translate"]))


__all__ = ["protected_terms"]
