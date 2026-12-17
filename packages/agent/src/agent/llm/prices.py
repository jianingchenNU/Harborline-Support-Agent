"""Price table (M3.7): researcher-verified model prices → exact integer micro-USD.

`evals/ledger/prices.yaml` holds one entry per model: four prices in USD per million tokens as
QUOTED strings (a YAML number is refused: it would pass through binary floating point), the
`source_url` (https) the price was read from and the date it was `checked`. A model that is not in
the table has no price, and the ledger refuses it. USD per million tokens x tokens = micro-USD,
so the arithmetic is exact in `Decimal`; the result is rounded UP to a whole micro-USD.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime
from decimal import ROUND_CEILING, Decimal, InvalidOperation
from pathlib import Path
from typing import Any, cast

import yaml
from pydantic import BaseModel, ConfigDict

_PRICE_FIELDS = (
    "input_per_mtok_usd",
    "output_per_mtok_usd",
    "cache_write_per_mtok_usd",
    "cache_read_per_mtok_usd",
)


class ModelPrice(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    model: str
    input_per_mtok_usd: Decimal
    output_per_mtok_usd: Decimal
    cache_write_per_mtok_usd: Decimal
    cache_read_per_mtok_usd: Decimal
    source_url: str
    checked: date


def _entry(model: str, raw: object) -> ModelPrice:
    if not isinstance(raw, dict):
        raise ValueError(f"price entry of {model} is not a mapping")
    data = cast("dict[str, Any]", raw)
    unknown = sorted(set(data) - {*_PRICE_FIELDS, "source_url", "checked"})
    if unknown:
        raise ValueError(f"price entry of {model} has unknown fields: {', '.join(unknown)}")
    prices: dict[str, Decimal] = {}
    for name in _PRICE_FIELDS:
        value = data.get(name)
        if not isinstance(value, str):
            raise ValueError(f"{model}: {name} must be a quoted decimal string")
        try:
            price = Decimal(value)
        except InvalidOperation:
            raise ValueError(f"{model}: {name} is not a decimal number") from None
        if not price.is_finite() or price < 0:
            raise ValueError(f"{model}: {name} must be a finite, non-negative number")
        prices[name] = price
    source_url = data.get("source_url")
    if not isinstance(source_url, str) or not source_url.startswith("https://"):
        raise ValueError(f"{model}: source_url must be an https URL")
    checked = data.get("checked")
    if isinstance(checked, datetime) or not isinstance(checked, date):
        raise ValueError(f"{model}: checked must be a date (YYYY-MM-DD)")
    return ModelPrice(model=model, source_url=source_url, checked=checked, **prices)


class PriceTable:
    def __init__(self, prices: Mapping[str, ModelPrice]) -> None:
        self._prices = dict(prices)

    @classmethod
    def load(cls, path: Path) -> PriceTable:
        raw: Any = yaml.safe_load(path.read_text(encoding="utf-8"))
        models: Any = cast("dict[Any, Any]", raw).get("models") if isinstance(raw, dict) else None
        if not isinstance(models, dict):
            raise ValueError(f"{path}: expected a top-level `models` mapping")
        entries = cast("dict[Any, Any]", models)
        return cls({str(name): _entry(str(name), entry) for name, entry in entries.items()})

    def get(self, model: str) -> ModelPrice | None:
        return self._prices.get(model)

    def cost_micro_usd(
        self,
        model: str,
        *,
        input_tokens: int,
        output_tokens: int,
        cache_write_tokens: int = 0,
        cache_read_tokens: int = 0,
    ) -> int:
        """Cost in whole micro-USD, never rounded down. `KeyError` for a model without a price."""
        price = self._prices[model]
        counts = (input_tokens, output_tokens, cache_write_tokens, cache_read_tokens)
        if min(counts) < 0:
            raise ValueError("token counts must not be negative")
        exact = (
            input_tokens * price.input_per_mtok_usd
            + output_tokens * price.output_per_mtok_usd
            + cache_write_tokens * price.cache_write_per_mtok_usd
            + cache_read_tokens * price.cache_read_per_mtok_usd
        )
        return int(exact.to_integral_value(rounding=ROUND_CEILING))


__all__ = ["ModelPrice", "PriceTable"]
