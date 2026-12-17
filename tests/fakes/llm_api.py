"""Late-bound access to `agent.llm.*` and `evals.*` (M3.7) plus shared builders.

Tests are written before the modules exist; `importlib` keeps them type-checkable and makes
a missing implementation show up as ModuleNotFoundError at the call.
"""

from __future__ import annotations

import base64
import importlib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage

REPO = Path(__file__).resolve().parents[2]
HAIKU = "claude-haiku-5-5"
FIXED_NOW = datetime(2026, 12, 16, 12, 0, 0, tzinfo=UTC)

PRICES_YAML = f"""\
models:
  {HAIKU}:
    input_per_mtok_usd: "0.10"
    output_per_mtok_usd: "0.50"
    cache_write_per_mtok_usd: "0.125"
    cache_read_per_mtok_usd: "0.01"
    source_url: https://platform.claude.com/docs/en/about-claude/pricing
    checked: 2026-12-16
"""


def llm(name: str) -> Any:
    """`llm("ledger")` -> the module `agent.llm.ledger`."""
    return importlib.import_module(f"agent.llm.{name}")


def evals_module(name: str) -> Any:
    """`evals_module("run")` -> the module `evals.run` (repo-root package)."""
    return importlib.import_module(f"evals.{name}")


def write_prices(path: Path, text: str = PRICES_YAML) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def fixed_clock() -> datetime:
    return FIXED_NOW


def make_ledger(
    tmp: Path,
    *,
    run_id: str = "run-1",
    phase: str = "M3",
    caps: Any = None,
    name: str = "ledger.jsonl",
) -> Any:
    mod = llm("ledger")
    table = llm("prices").PriceTable.load(write_prices(tmp / "prices.yaml"))
    return mod.Ledger(
        tmp / name,
        table,
        phase=phase,
        run_id=run_id,
        caps=caps if caps is not None else mod.Caps(),
        clock=fixed_clock,
    )


def messages(text: str = "Where is my order?", *, system: str = "Classify.") -> list[BaseMessage]:
    return [SystemMessage(content=system), HumanMessage(content=text)]


def image_messages(data: bytes, text: str = "Describe.") -> list[BaseMessage]:
    return [
        SystemMessage(content="Vision."),
        HumanMessage(
            content=[
                {"type": "text", "text": text},
                {
                    "type": "image",
                    "base64": base64.b64encode(data).decode("ascii"),
                    "mime_type": "image/jpeg",
                },
            ]
        ),
    ]
