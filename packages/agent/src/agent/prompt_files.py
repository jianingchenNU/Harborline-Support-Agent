"""Prompt files (`packages/agent/prompts/*.md`, shipped inside the package as `agent/prompts`).

The first line of every file is a version header, `<!-- version: ... -->`; the rest is the prompt.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import cache
from importlib import resources

_HEADER = re.compile(r"<!--\s*version:\s*(\S.*?)\s*-->")


@dataclass(frozen=True)
class Prompt:
    name: str
    version: str
    text: str


@cache
def load_prompt(name: str) -> Prompt:
    """Load `agent/prompts/<name>.md`; a missing file or header is a programming error."""
    raw = resources.files("agent").joinpath("prompts", f"{name}.md").read_text(encoding="utf-8")
    first, _, rest = raw.partition("\n")
    header = _HEADER.fullmatch(first.strip())
    if header is None:
        raise ValueError(f"prompt {name!r} has no version header on its first line")
    return Prompt(name=name, version=header.group(1), text=rest.strip())


__all__ = ["Prompt", "load_prompt"]
