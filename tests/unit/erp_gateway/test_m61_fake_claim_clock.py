"""M6.1 (coordinator ruling 2026-12-20): `FakeErpAdapter` takes an optional clock for the date of
a claim it creates (`FakeErpAdapter.from_seed_dir(path, logistics, clock=callable)`); the default
is unchanged (the real UTC now). features/06 "Small in-policy claim" runs with now = 2026-12-08."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from common.money import Money
from erp_gateway.fake import FakeErpAdapter
from erp_gateway.models import ClaimLineInput
from erp_gateway.tracking import FakeLogisticsGateway
from fakes.erp_backends import copy_fixture_dir
from fakes.erp_builders import idem_key

B, SO = "B-10421", "SO-2026-01842"
THEN = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)


async def claim_of(erp: FakeErpAdapter) -> object:
    return await erp.create_claim(
        B,
        SO,
        claim_type="damage",
        lines=[
            ClaimLineInput(
                sku="P-100", qty_affected=1, amount=Money(amount_minor=500, currency="EUR")
            )
        ],
        description="cracked",
        idempotency_key=idem_key(),
    )


def adapter(tmp: Path, **kw: object) -> FakeErpAdapter:
    seed = copy_fixture_dir(tmp / "erp")
    return FakeErpAdapter.from_seed_dir(seed, FakeLogisticsGateway.from_seed_dir(seed), **kw)  # type: ignore[arg-type]


async def opened_dates(erp: FakeErpAdapter) -> list[str]:
    return [str(c.opened_at)[:10] for c in await erp.get_claims(B, SO)]


async def test_a_created_claim_is_dated_with_the_injected_clock(tmp_path: Path) -> None:
    erp = adapter(tmp_path, clock=lambda: THEN)
    await claim_of(erp)
    assert await opened_dates(erp) == ["2026-12-08"]


async def test_without_a_clock_the_claim_is_dated_today(tmp_path: Path) -> None:
    erp = adapter(tmp_path)
    await claim_of(erp)
    assert await opened_dates(erp) == [datetime.now(UTC).date().isoformat()]
