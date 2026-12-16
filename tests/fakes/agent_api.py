"""Late-bound access to the `agent` package (M3.2 onwards).

The tests are written before the package exists; going through `importlib` keeps them
type-checkable and makes a missing implementation show up as ModuleNotFoundError at the call.
"""

from __future__ import annotations

import importlib
from typing import Any


def agent_module(name: str) -> Any:
    """`agent_module("normalize.mime")` -> the module `agent.normalize.mime`."""
    return importlib.import_module(f"agent.{name}")


def lookup(attr: str, *modules: str) -> Any:
    """First module of `agent.<module>` that defines `attr` (the plan allows `agent.graph` or
    `agent.pipeline` to hold the graph entry points)."""
    last: Exception | None = None
    for name in modules:
        mod = agent_module(name)
        if hasattr(mod, attr):
            return getattr(mod, attr)
        last = AttributeError(f"agent.{name} has no {attr}")
    assert last is not None
    raise last
