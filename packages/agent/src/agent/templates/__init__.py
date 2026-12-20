"""Fixed message templates (`agent/templates/*.md`; m5b-plan §7.3). No model reads them.

The first line of every file is a version header, `<!-- version: ... -->` (the AGENTS.md prompt
rule applied to templates); the rest is the text, sent as it is (no placeholders).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import cache
from importlib import resources

_HEADER = re.compile(r"<!--\s*version:\s*(\S.*?)\s*-->")


@dataclass(frozen=True)
class Template:
    name: str
    version: str
    text: str


@cache
def load_template(name: str) -> Template:
    """Load `agent/templates/<name>.md`; a missing file or header is a programming error."""
    raw = resources.files("agent").joinpath("templates", f"{name}.md").read_text(encoding="utf-8")
    first, _, rest = raw.partition("\n")
    header = _HEADER.fullmatch(first.strip())
    if header is None:
        raise ValueError(f"template {name!r} has no version header on its first line")
    return Template(name=name, version=header.group(1), text=rest.strip())


__all__ = ["Template", "load_template"]
