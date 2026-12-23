"""The service clock (M6.4, lead ruling for the demo set; plan §13 "Demo clock").

`resolve_clock` is the one factory api, worker and commerce-mcp build their clock with. Unset,
it is the real UTC clock (`common.time.utcnow`). Set (HARBORLINE_FIXED_NOW, ISO-8601 UTC), it
is a constant clock, allowed ONLY with replayed models and the fake ERP (commerce-mcp, which has
no model, passes `model_mode=None`: the fake ERP alone): the demo set's dates
(delivery, claim window, approval tokens) are then the dates the committed cassettes saw. With any
other model mode or ERP adapter the service refuses to start (`FixedClockRefused`). Only
`make demo` sets the variable.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from common.time import ensure_utc, utcnow

ENV_NAME = "HARBORLINE_FIXED_NOW"


class FixedClockRefused(RuntimeError):
    """A fixed clock outside replay models and the fake ERP (the message names the variable)."""


def refusal_message(model_mode: str | None, erp_adapter: str) -> str:
    if model_mode is None:
        return (
            f"{ENV_NAME} is set, but a fixed clock is allowed only with ERP_ADAPTER=fake "
            f"(got ERP_ADAPTER={erp_adapter}); unset {ENV_NAME}"
        )
    return (
        f"{ENV_NAME} is set, but a fixed clock is allowed only with MODEL_MODE=replay and "
        f"ERP_ADAPTER=fake (got MODEL_MODE={model_mode}, ERP_ADAPTER={erp_adapter}); "
        f"unset {ENV_NAME}"
    )


def fixed_clock_allowed(model_mode: str | None, erp_adapter: str) -> bool:
    """`model_mode=None`: a service without a model (commerce-mcp); only the adapter condition
    applies there, the replay condition is enforced by api and worker on the same `make demo`."""
    return (model_mode is None or model_mode == "replay") and erp_adapter == "fake"


def resolve_clock(
    fixed_now: datetime | None, *, model_mode: str | None, erp_adapter: str
) -> Callable[[], datetime]:
    if fixed_now is None:
        return utcnow
    if not fixed_clock_allowed(model_mode, erp_adapter):
        raise FixedClockRefused(refusal_message(model_mode, erp_adapter))
    fixed = ensure_utc(fixed_now)

    def fixed_clock() -> datetime:
        return fixed

    return fixed_clock


__all__ = [
    "ENV_NAME",
    "FixedClockRefused",
    "fixed_clock_allowed",
    "refusal_message",
    "resolve_clock",
]
