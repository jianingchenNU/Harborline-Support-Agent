"""M5.2a verification finding 2: `make up*` rebuilds the app images.

Compose keeps the old `harborline/*:dev` image after a code change unless `--build` is given,
so a stale commerce-mcp crashed with old code. Static parse of the Makefile."""

from __future__ import annotations

import re
from pathlib import Path

MAKEFILE = Path(__file__).resolve().parents[3] / "Makefile"


def _up_recipes() -> dict[str, list[str]]:
    recipes: dict[str, list[str]] = {}
    target: str | None = None
    for line in MAKEFILE.read_text().splitlines():
        m = re.match(r"^(up(?:-[\w-]+)?):", line)
        if m:
            name: str = m.group(1)
            target = name
            recipes[name] = []
        elif line.startswith("\t") and target:
            recipes[target].append(line.strip())
        elif line.strip() and not line.startswith("\t"):
            target = None
    return recipes


def test_the_up_targets_exist() -> None:
    assert {"up", "up-lite", "up-rag", "up-obs"} <= set(_up_recipes())


def test_every_up_target_that_starts_services_builds_the_images() -> None:
    checked = 0
    for name, lines in _up_recipes().items():
        for line in lines:
            if re.search(r"\bup\b", line) and "COMPOSE" in line:
                checked += 1
                assert "--build" in line, f"{name}: {line}"
    assert checked >= 4
