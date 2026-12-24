"""The service clock (M6.4, lead ruling for the demo set; plan §13 "Demo clock").

`resolve_clock` is the one factory api, worker and commerce-mcp build their clock with. Unset,
it is the real UTC clock (`common.time.utcnow`). Set (HARBORLINE_FIXED_NOW, ISO-8601 UTC), it
is a constant clock, allowed ONLY with replayed models and the fake ERP (commerce-mcp, which has
no model, passes `model_mode=None`: the fake ERP alone): the demo set's dates
(delivery, claim window, approval tokens) are then the dates the committed cassettes saw. With any
other model mode or ERP adapter the service refuses to start (`FixedClockRefused`). Only
`make demo` sets the variable.

The live demo needs a clock that runs (M8.1, owner 2026-12-24): HARBORLINE_CLOCK_OFFSET_SECONDS, the
same number for the three services, is added to the real clock. It is allowed ONLY with live
models (commerce-mcp: no model), the fake ERP and the demo database. A fixed clock stays refused
with live models. Only `make demo-live` sets it.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from urllib.parse import urlsplit

from common.time import ensure_utc, utcnow

ENV_NAME = "HARBORLINE_FIXED_NOW"
OFFSET_ENV_NAME = "HARBORLINE_CLOCK_OFFSET_SECONDS"
DEMO_DATABASE = "harborline_demo"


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


def database_name(url: str) -> str:
    """The database of a connection URL (the URL carries a password: never log it)."""
    return urlsplit(url).path.lstrip("/")


def running_clock_allowed(model_mode: str | None, erp_adapter: str, database: str) -> bool:
    return model_mode in (None, "live") and erp_adapter == "fake" and database == DEMO_DATABASE


def running_refusal_message() -> str:
    return (
        f"{OFFSET_ENV_NAME} is set, but the running demo clock is allowed only with "
        f"MODEL_MODE=live, ERP_ADAPTER=fake and the database {DEMO_DATABASE}; "
        f"unset {OFFSET_ENV_NAME}"
    )


def resolve_clock(
    fixed_now: datetime | None,
    *,
    model_mode: str | None,
    erp_adapter: str,
    offset_seconds: int | None = None,
    database: str = "",
) -> Callable[[], datetime]:
    if offset_seconds is not None:
        if fixed_now is not None or not running_clock_allowed(model_mode, erp_adapter, database):
            raise FixedClockRefused(running_refusal_message())
        offset = timedelta(seconds=offset_seconds)

        def running_clock() -> datetime:
            return utcnow() + offset

        return running_clock
    if fixed_now is None:
        return utcnow
    if not fixed_clock_allowed(model_mode, erp_adapter):
        raise FixedClockRefused(refusal_message(model_mode, erp_adapter))
    fixed = ensure_utc(fixed_now)

    def fixed_clock() -> datetime:
        return fixed

    return fixed_clock


__all__ = [
    "DEMO_DATABASE",
    "ENV_NAME",
    "OFFSET_ENV_NAME",
    "FixedClockRefused",
    "database_name",
    "fixed_clock_allowed",
    "refusal_message",
    "resolve_clock",
    "running_clock_allowed",
    "running_refusal_message",
]
