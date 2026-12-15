"""UCI Online Retail II → neutral seed JSONL in data/build/ (data.md §2, task M1.2).

D1 is used for realistic *values* only. Output records are `erp_gateway.seed` models.
Deterministic: every random choice uses `random.Random(f"{seed}:{ref}:{purpose}")`, so the
output does not depend on processing order or PYTHONHASHSEED; same input + config ⇒
byte-identical files.

Usage: uv run python data/transform_online_retail.py [--raw data/raw] [--out data/build]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import statistics
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_EVEN, Decimal
from pathlib import Path
from typing import Any, Literal

import yaml
from faker import Faker
from pydantic import BaseModel

from common.money import minor_units
from erp_gateway.seed import (
    Buyer,
    Contact,
    CreditNote,
    Document,
    Equipment,
    Event,
    FxRate,
    Invoice,
    Order,
    OrderLine,
    Payment,
    PaymentTerms,
    Product,
    SeedRecord,
    Shipment,
    ShipMode,
)

HERE = Path(__file__).resolve().parent

# ---------------------------------------------------------------------------- config


@dataclass(frozen=True)
class TransformConfig:
    seed: int = 20261209
    now: datetime = datetime(2026, 12, 9, tzinfo=UTC)
    inflation: Decimal = Decimal("1.55")
    gbp_usd: Decimal = Decimal("1.27")
    n_products: int = 1500
    n_buyers: int = 600
    max_orders: int = 6000
    order_window_days: int = 21
    history_months: int = 18
    flag_rate: float = 0.03
    delay_rate: float = 0.08
    late_rate: float = 0.05
    overpaid_rate: float = 0.02
    partial_rate: float = 0.01
    verified_rate: float = 0.85
    cancel_rate: float = 0.02
    # Shipment mode by order value in USD minor units (data.md §2 step 6): from fcl → SEA_FCL,
    # from lcl → SEA_LCL, from air → AIR, else EXPRESS. Only sea shipments have containers.
    sea_fcl_min_usd_minor: int = 1_500_000
    sea_lcl_min_usd_minor: int = 300_000
    air_min_usd_minor: int = 100_000
    # Wholesale calibration (a Ningbo exporter, not a UK web shop): D1 quantities are multiplied,
    # then rounded up to carton multiples. With 12 the median order is ≈ USD 11k (p10 ≈ 3.8k,
    # p90 ≈ 47k) against ≈ 0.9k for the raw data.
    wholesale_multiplier: int = 12
    # Payment terms by order value (USD minor): below tt_full_max → 100% T/T before shipment;
    # up to lc_min → 30/70 T/T; from lc_min → L/C at sight, only for L/C-capable buyers
    # (buyer.payment_terms == "L/C at sight"), else 30/70 T/T.
    tt_full_max_usd_minor: int = 500_000
    lc_min_usd_minor: int = 3_000_000
    lc_buyer_rate: float = 0.30
    # Units of currency per 1 USD (fixed snapshot; same convention as common.money.convert;
    # also seeded as Odoo res.currency.rate with USD as company currency).
    fx: dict[str, Decimal] = field(
        default_factory=lambda: {
            "USD": Decimal("1"),
            "EUR": Decimal("0.92"),
            "GBP": Decimal("0.79"),
            "AUD": Decimal("1.52"),
            "JPY": Decimal("150"),
            "BHD": Decimal("0.376"),
        }
    )


@dataclass(frozen=True)
class RawRow:
    invoice: str
    stock_code: str
    description: str
    quantity: int
    invoice_date: datetime
    price: Decimal
    customer_id: str | None
    country: str


# D1 country names → (ISO alpha-2, currency, Faker locale)
COUNTRIES: dict[str, tuple[str, str, str]] = {
    "United Kingdom": ("GB", "GBP", "en_GB"),
    "Channel Islands": ("JE", "GBP", "en_GB"),
    "EIRE": ("IE", "EUR", "en_IE"),
    "France": ("FR", "EUR", "fr_FR"),
    "Germany": ("DE", "EUR", "de_DE"),
    "Belgium": ("BE", "EUR", "nl_BE"),
    "Netherlands": ("NL", "EUR", "nl_NL"),
    "Spain": ("ES", "EUR", "es_ES"),
    "Portugal": ("PT", "EUR", "pt_PT"),
    "Italy": ("IT", "EUR", "it_IT"),
    "Austria": ("AT", "EUR", "de_AT"),
    "Finland": ("FI", "EUR", "fi_FI"),
    "Greece": ("GR", "EUR", "el_GR"),
    "Cyprus": ("CY", "EUR", "el_CY"),
    "Malta": ("MT", "EUR", "en_GB"),
    "Lithuania": ("LT", "EUR", "lt_LT"),
    "USA": ("US", "USD", "en_US"),
    "Australia": ("AU", "AUD", "en_AU"),
    "Japan": ("JP", "JPY", "ja_JP"),
    "Bahrain": ("BH", "BHD", "ar_AA"),
    "Switzerland": ("CH", "USD", "de_CH"),
    "Denmark": ("DK", "USD", "da_DK"),
    "Sweden": ("SE", "USD", "sv_SE"),
    "Norway": ("NO", "USD", "no_NO"),
    "Poland": ("PL", "USD", "pl_PL"),
    "Czech Republic": ("CZ", "USD", "cs_CZ"),
    "Iceland": ("IS", "USD", "is_IS"),
    "Israel": ("IL", "USD", "he_IL"),
    "Canada": ("CA", "USD", "en_CA"),
    "Brazil": ("BR", "USD", "pt_BR"),
    "Singapore": ("SG", "USD", "en_US"),
    "Hong Kong": ("HK", "USD", "zh_TW"),
    "Korea": ("KR", "USD", "ko_KR"),
    "Thailand": ("TH", "USD", "th_TH"),
    "United Arab Emirates": ("AE", "USD", "ar_AA"),
    "Saudi Arabia": ("SA", "USD", "ar_AA"),
    "Lebanon": ("LB", "USD", "ar_AA"),
    "RSA": ("ZA", "USD", "en_US"),
    "Nigeria": ("NG", "USD", "en_US"),
    "Bermuda": ("BM", "USD", "en_US"),
    "West Indies": ("JM", "USD", "en_US"),
}
DEFAULT_COUNTRY = ("US", "USD", "en_US")

POD_BY_COUNTRY = {
    "GB": "GBFXT", "JE": "GBFXT", "IE": "IEDUB", "FR": "FRLEH", "DE": "DEHAM", "BE": "BEANR",
    "NL": "NLRTM", "ES": "ESVLC", "PT": "PTLIS", "IT": "ITGOA", "US": "USLAX", "AU": "AUSYD",
    "JP": "JPTYO", "BH": "BHKBS", "CA": "CAVAN", "SG": "SGSIN", "HK": "HKHKG", "AE": "AEJEA",
}  # fmt: skip
TRANSIT_DAYS = {"US": 16, "CA": 18, "AU": 18, "JP": 5, "HK": 4, "SG": 8, "BH": 22, "AE": 20}
POL = "CNNGB"
SEA_CARRIERS = [("MAERSK", "MSKU"), ("MSC", "MSCU"), ("CMA CGM", "CMAU"), ("COSCO", "CSNU"),
                ("HAPAG-LLOYD", "HLXU"), ("ONE", "ONEU"), ("EVERGREEN", "EGHU")]  # fmt: skip
AIR_CARRIERS = ["LUFTHANSA CARGO", "CATHAY CARGO"]
EXPRESS_CARRIERS = ["DHL EXPRESS", "FEDEX"]
VESSELS = ["MAERSK EINDHOVEN", "MSC GULSUN", "CMA CGM JACQUES SAADE", "COSCO SHIPPING UNIVERSE",
           "BERLIN EXPRESS", "ONE INNOVATION", "EVER ACE"]  # fmt: skip
PAYMENT_TERMS = ("30/70 T/T", "100% T/T before shipment", "L/C at sight")
INCOTERMS = ("EXW", "FOB", "CIF", "DAP", "DDP")
CERTS_BY_HS = {"6912": ["FDA", "LFGB"], "9503": ["EN71"], "9504": ["EN71"]}

# ---------------------------------------------------------------------------- pure helpers

_ISO6346_LETTERS = {
    ch: v
    for ch, v in zip(
        "ABCDEFGHIJKLMNOPQRSTUVWXYZ",
        [
            10,
            12,
            13,
            14,
            15,
            16,
            17,
            18,
            19,
            20,
            21,
            23,
            24,
            25,
            26,
            27,
            28,
            29,
            30,
            31,
            32,
            34,
            35,
            36,
            37,
            38,
        ],
        strict=True,
    )
}


def iso6346_check_digit(first10: str) -> int:
    """ISO 6346 check digit for owner code (4 letters) + 6-digit serial; 10 maps to 0."""
    owner, serial = first10[:4], first10[4:]
    if (
        len(first10) != 10
        or not (owner.isascii() and owner.isalpha() and owner.isupper())
        or not (serial.isascii() and serial.isdigit())
    ):
        raise ValueError(f"expected 4 letters + 6 digits, got {first10!r}")
    total = 0
    for i, ch in enumerate(first10):
        value = _ISO6346_LETTERS[ch] if ch.isalpha() else int(ch)
        total += value * (2**i)
    return total % 11 % 10


def is_valid_iso6346(number: str) -> bool:
    if len(number) != 11 or not number[10].isdigit():
        return False
    try:
        return iso6346_check_digit(number[:10]) == int(number[10])
    except ValueError:
        return False


def usd_minor_from_gbp(price_gbp: Decimal, cfg: TransformConfig) -> int:
    usd = price_gbp * cfg.gbp_usd * cfg.inflation * 100
    return int(usd.quantize(Decimal(1), rounding=ROUND_HALF_EVEN))


def carton_qty_for(list_price_usd_minor: int) -> int:
    """Cheaper items ship in larger cartons (monotone non-increasing in price)."""
    if list_price_usd_minor < 200:
        return 48
    if list_price_usd_minor < 500:
        return 24
    if list_price_usd_minor < 1500:
        return 12
    return 6


def round_to_carton(qty: int, carton: int) -> int:
    """Smallest multiple of `carton` that is ≥ qty, and at least one carton."""
    return max(carton, -(-qty // carton) * carton)


def payment_terms_for(order_usd_minor: int, lc_capable: bool, cfg: TransformConfig) -> PaymentTerms:
    """Terms by order value (see `TransformConfig`); L/C at sight only for L/C-capable buyers."""
    if order_usd_minor < cfg.tt_full_max_usd_minor:
        return "100% T/T before shipment"
    if order_usd_minor >= cfg.lc_min_usd_minor and lc_capable:
        return "L/C at sight"
    return "30/70 T/T"


def shipment_mode_for(order_usd_minor: int, cfg: TransformConfig) -> ShipMode:
    if order_usd_minor >= cfg.sea_fcl_min_usd_minor:
        return "SEA_FCL"
    if order_usd_minor >= cfg.sea_lcl_min_usd_minor:
        return "SEA_LCL"
    if order_usd_minor >= cfg.air_min_usd_minor:
        return "AIR"
    return "EXPRESS"


def stock_code_from_cell(value: object) -> str:
    """StockCode cell → SKU string exactly as in the source: numeric cells arrive from the
    spreadsheet as floats (37446.0) and must become '37446'; '85123A' stays as is."""
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        raise TypeError(f"expected a StockCode cell (number or text), got {type(value).__name__}")
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def hs_code_for(description: str, hs_map: dict[str, str]) -> str | None:
    text = description.lower()
    for keyword, code in hs_map.items():
        if keyword.lower() in text:
            return code
    return None


def shift_dates(dates: list[datetime], now: datetime) -> list[datetime]:
    """Shift all dates by one whole-day offset so the latest lands on the day before `now`."""
    if not dates:
        return []
    latest = max(dates)
    target_day = (now - timedelta(days=1)).date()
    offset = timedelta(days=(target_day - latest.date()).days)
    shifted = [d + offset for d in dates]
    if max(shifted) > now:  # only if `now` is not midnight and latest is late in the day
        extra = max(shifted) - now
        shifted = [d - extra for d in shifted]
    return shifted


def convert_minor(amount_usd_minor: int, currency: str, fx: dict[str, Decimal]) -> int:
    """USD minor units → `currency` minor units; `fx[c]` = units of c per 1 USD (half-even)."""
    usd = Decimal(amount_usd_minor) / 100
    amount = usd * fx[currency]
    exponent = minor_units(currency)
    return int((amount * (Decimal(10) ** exponent)).quantize(Decimal(1), ROUND_HALF_EVEN))


def _rng(cfg: TransformConfig, *parts: object) -> random.Random:
    return random.Random(":".join([str(cfg.seed), *map(str, parts)]))


def _slug(text: str) -> str:
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", ascii_text.lower()).strip("-")


# ---------------------------------------------------------------------------- transform


# D1 service/adjustment codes that are not products (postage, fees, manual, samples, tests).
_NON_PRODUCT_CODES = {
    "POST", "DOT", "M", "D", "C2", "C3", "S", "B", "BANK CHARGES", "AMAZONFEE", "ADJUST",
    "ADJUST2", "CRUK", "PADS", "SP1002", "TEST001", "TEST002", "DCGSSBOY", "DCGSSGIRL",
}  # fmt: skip


def _is_product_code(code: str) -> bool:
    return (
        bool(code)
        and " " not in code
        and any(ch.isdigit() for ch in code)
        and code.upper() not in _NON_PRODUCT_CODES
        and not code.lower().startswith("gift_")
    )


def transform(
    rows: Iterable[RawRow], cfg: TransformConfig, hs_map: dict[str, str]
) -> dict[str, list[SeedRecord]]:
    rows = [r for r in rows if r.customer_id]
    normal = [r for r in rows if not r.invoice.startswith("C")]
    cancels = [r for r in rows if r.invoice.startswith("C")]

    products = _products(normal, cfg, hs_map)
    product_by_sku = {p.sku: p for p in products}

    buyers, buyer_country = _buyers(normal, cfg)
    buyer_ids = {b.ref for b in buyers}
    contacts = _contacts(buyers, buyer_country, cfg)

    # Time shift over every dated row we keep, so gaps stay consistent.
    kept = [r for r in rows if f"B-{r.customer_id}" in buyer_ids]
    shifted = dict(
        zip(
            [id(r) for r in kept],
            shift_dates([r.invoice_date.replace(tzinfo=UTC) for r in kept], cfg.now),
            strict=True,
        )
    )

    orders, lines = _orders(
        [r for r in normal if f"B-{r.customer_id}" in buyer_ids],
        shifted, product_by_sku, {b.ref: b for b in buyers}, cfg,
    )  # fmt: skip
    invoices, payments = _invoices_payments(orders, cfg)
    credit_notes = _credit_notes(
        [r for r in cancels if f"B-{r.customer_id}" in buyer_ids],
        shifted, orders, invoices, payments, product_by_sku, cfg,
    )  # fmt: skip
    shipments, equipment, events = _logistics(orders, {b.ref: b for b in buyers}, cfg)
    documents = _documents(orders, shipments, events)
    used = sorted({b.currency for b in buyers} | {"USD"})
    fx_rates = [FxRate(ref=f"FX-{c}", currency=c, units_per_usd=str(cfg.fx[c])) for c in used]

    out: dict[str, Sequence[SeedRecord]] = {
        "fx_rates": fx_rates,
        "products": products,
        "buyers": buyers,
        "contacts": contacts,
        "orders": orders,
        "order_lines": lines,
        "invoices": invoices,
        "payments": payments,
        "credit_notes": credit_notes,
        "shipments": shipments,
        "equipment": equipment,
        "events": events,
        "documents": documents,
    }
    return {k: sorted(v, key=lambda r: r.ref) for k, v in out.items()}


def _products(normal: list[RawRow], cfg: TransformConfig, hs_map: dict[str, str]) -> list[Product]:
    qty: Counter[str] = Counter()
    descriptions: dict[str, Counter[str]] = defaultdict(Counter)
    prices: dict[str, list[Decimal]] = defaultdict(list)
    line_qty: dict[str, list[int]] = defaultdict(list)
    for r in normal:
        if not _is_product_code(r.stock_code) or r.quantity <= 0 or r.price <= 0:
            continue
        qty[r.stock_code] += r.quantity
        descriptions[r.stock_code][r.description.strip()] += 1
        prices[r.stock_code].append(r.price)
        line_qty[r.stock_code].append(r.quantity)
    top = sorted(qty, key=lambda c: (-qty[c], c))[: cfg.n_products]
    result: list[Product] = []
    for code in top:
        name = min(descriptions[code].items(), key=lambda kv: (-kv[1], kv[0]))[0] or code
        price = usd_minor_from_gbp(statistics.median(prices[code]), cfg)
        carton = carton_qty_for(price)
        hs = hs_code_for(name, hs_map)
        certs = sorted({*CERTS_BY_HS.get(hs or "", []), "REACH"})
        result.append(
            Product(
                ref=f"P-{code}",
                sku=code,
                name=name.title(),
                list_price_usd_minor=price,
                moq=round_to_carton(
                    int(statistics.median(line_qty[code]) * cfg.wholesale_multiplier), carton
                ),
                carton_qty=carton,
                hs_code=hs,
                certifications=certs,
                category=f"hs-{hs}" if hs else "giftware",
            )
        )
    return result


def _buyers(normal: list[RawRow], cfg: TransformConfig) -> tuple[list[Buyer], dict[str, str]]:
    invoices: dict[str, set[str]] = defaultdict(set)
    country: dict[str, str] = {}
    for r in normal:
        if r.customer_id is None:  # filtered earlier; keeps the type checker honest
            continue
        invoices[r.customer_id].add(r.invoice)
        country.setdefault(r.customer_id, r.country)
    top = sorted(invoices, key=lambda c: (-len(invoices[c]), c))[: cfg.n_buyers]
    buyers: list[Buyer] = []
    locales: dict[str, str] = {}
    for cid in top:
        ref = f"B-{cid}"
        alpha2, currency, locale = COUNTRIES.get(country[cid], DEFAULT_COUNTRY)
        fake = Faker(locale)
        fake.seed_instance(f"{cfg.seed}:{ref}:name")
        rng = _rng(cfg, ref, "buyer")
        flags: list[str] = []
        if rng.random() < cfg.flag_rate:
            flags.append(rng.choice(["vip", "credit_hold"]))
        buyers.append(
            Buyer(
                ref=ref,
                name=fake.company(),
                country=alpha2,
                currency=currency,
                payment_terms=rng.choice(("30/70 T/T", "100% T/T before shipment")),
                lc_capable=rng.random() < cfg.lc_buyer_rate,
                incoterm=rng.choice(INCOTERMS),
                flags=flags,  # pyright: ignore[reportArgumentType]
            )
        )
        locales[ref] = locale
    return buyers, locales


def _contacts(buyers: list[Buyer], locales: dict[str, str], cfg: TransformConfig) -> list[Contact]:
    result: list[Contact] = []
    for b in buyers:
        rng = _rng(cfg, b.ref, "contacts")
        fake = Faker(locales[b.ref])
        fake.seed_instance(f"{cfg.seed}:{b.ref}:contacts")
        domain = f"{_slug(b.name) or b.ref.lower()}.example"
        for n in range(1, rng.randint(1, 3) + 1):
            first, last = fake.first_name(), fake.last_name()
            local = _slug(f"{first}.{last}").replace("-", ".") or f"contact{n}"
            result.append(
                Contact(
                    ref=f"C-{b.ref}-{n}",
                    buyer_ref=b.ref,
                    name=f"{first} {last}",
                    email=f"{local}@{domain}",
                    verified=rng.random() < cfg.verified_rate,
                )
            )
    return result


SO_NUMBER_BASE = 10000


def _status_for_age(days: float) -> str:
    if days <= 10:
        return "PENDING_DEPOSIT"
    if days <= 35:
        return "IN_PRODUCTION"
    if days <= 45:
        return "READY_TO_SHIP"
    if days <= 70:
        return "SHIPPED"
    if days <= 80:
        return "ARRIVED"
    return "DELIVERED"


def _orders(
    normal: list[RawRow],
    shifted: dict[int, datetime],
    product_by_sku: dict[str, Product],
    buyers: dict[str, Buyer],
    cfg: TransformConfig,
) -> tuple[list[Order], list[OrderLine]]:
    by_buyer: dict[str, list[RawRow]] = defaultdict(list)
    for r in normal:
        by_buyer[f"B-{r.customer_id}"].append(r)
    window = timedelta(days=cfg.order_window_days)
    earliest = cfg.now - timedelta(days=round(cfg.history_months * 30.44))
    groups: list[tuple[datetime, str, list[RawRow]]] = []
    for ref in sorted(by_buyer):
        rows = sorted(by_buyer[ref], key=lambda r: (shifted[id(r)], r.invoice, r.stock_code))
        current: list[RawRow] = []
        start: datetime | None = None
        for r in rows:
            d = shifted[id(r)]
            if start is None or d > start + window:
                if current and start is not None:
                    groups.append((start, ref, current))
                current, start = [], d
            current.append(r)
        if current and start is not None:
            groups.append((start, ref, current))
    groups = [g for g in groups if g[0] >= earliest]
    groups.sort(key=lambda g: (g[0], g[1]))
    groups = groups[-cfg.max_orders :]

    orders: list[Order] = []
    lines: list[OrderLine] = []
    po_seq: Counter[str] = Counter()
    seq = 0
    for start, ref, rows in groups:
        buyer = buyers[ref]
        qty: Counter[str] = Counter()
        for r in rows:
            if r.stock_code in product_by_sku and r.quantity > 0:
                qty[r.stock_code] += r.quantity
        if not qty:
            continue
        seq += 1
        # 10001+: numbers below 10000 are reserved for hand-made feature fixtures
        # (e.g. SO-2026-01842), which are seeded into the same Odoo.
        so_no = f"SO-2026-{SO_NUMBER_BASE + seq:05d}"
        po_seq[ref] += 1
        prefix = (re.sub(r"[^A-Z]", "", _slug(buyer.name).upper())[:2] or "PO").ljust(2, "X")
        order_lines: list[OrderLine] = []
        usd_minor = 0
        for n, sku in enumerate(sorted(qty), start=1):
            product = product_by_sku[sku]
            price = convert_minor(product.list_price_usd_minor, buyer.currency, cfg.fx)
            order_qty = round_to_carton(qty[sku] * cfg.wholesale_multiplier, product.carton_qty)
            usd_minor += order_qty * product.list_price_usd_minor
            order_lines.append(
                OrderLine(
                    ref=f"{so_no}-L{n:03d}",
                    order_ref=so_no,
                    product_ref=product.ref,
                    qty=order_qty,
                    price_unit_minor=price,
                    subtotal_minor=price * order_qty,
                )
            )
        age_days = (cfg.now - start).total_seconds() / 86400
        status = _status_for_age(age_days)
        terms = payment_terms_for(usd_minor, buyer.lc_capable, cfg)
        if terms == "L/C at sight" and status == "PENDING_DEPOSIT":
            status = "IN_PRODUCTION"  # no deposit under L/C
        if status in ("PENDING_DEPOSIT", "IN_PRODUCTION") and (
            _rng(cfg, so_no, "cancel").random() < cfg.cancel_rate
        ):
            status = "CANCELLED"
        orders.append(
            Order(
                ref=so_no,
                so_no=so_no,
                buyer_ref=ref,
                po_no=f"{prefix}-{1000 + po_seq[ref]}",
                date_order=start,
                currency=buyer.currency,
                incoterm=buyer.incoterm,
                payment_terms=terms,
                status=status,  # pyright: ignore[reportArgumentType]
                amount_total_minor=sum(line.subtotal_minor for line in order_lines),
            )
        )
        lines.extend(order_lines)
    return orders, lines


_SHIPPED = ("SHIPPED", "ARRIVED", "DELIVERED")


def _ship_date(order: Order) -> datetime:
    return order.date_order + timedelta(days=40)


def _invoices_payments(
    orders: list[Order], cfg: TransformConfig
) -> tuple[list[Invoice], list[Payment]]:
    invoices: list[Invoice] = []
    payments: list[Payment] = []
    for o in orders:
        if o.status == "CANCELLED":
            continue
        rng = _rng(cfg, o.ref, "pay")
        total = o.amount_total_minor
        plan: list[tuple[str, datetime, int]] = []
        if o.payment_terms == "30/70 T/T":
            deposit = int((Decimal(total) * Decimal("0.3")).quantize(Decimal(1), ROUND_HALF_EVEN))
            plan.append(("deposit", o.date_order + timedelta(days=1), deposit))
            if o.status in _SHIPPED:
                plan.append(("balance", _ship_date(o), total - deposit))
        elif o.payment_terms == "100% T/T before shipment":
            plan.append(("deposit", o.date_order + timedelta(days=1), total))
        elif o.status in _SHIPPED:
            plan.append(("commercial", _ship_date(o), total))
        for kind, date, amount in plan:
            inv = Invoice(
                ref=f"INV-{o.so_no}-{kind[:3].upper()}",
                order_ref=o.ref,
                kind=kind,  # pyright: ignore[reportArgumentType]
                date=min(date, cfg.now),
                currency=o.currency,
                amount_minor=amount,
            )
            invoices.append(inv)
            paid = (kind == "deposit" and o.status != "PENDING_DEPOSIT") or (
                kind != "deposit" and o.status in ("ARRIVED", "DELIVERED")
            )
            if not paid:
                continue
            roll = rng.random()
            anomaly: str | None = None
            pay_amount = amount
            delay = timedelta(days=rng.randint(1, 7))
            if roll < cfg.late_rate:
                anomaly, delay = "late", timedelta(days=rng.randint(30, 45))
            elif kind != "deposit" and roll < cfg.late_rate + cfg.overpaid_rate:
                anomaly = "overpaid"
                pay_amount = amount + max(1, amount * rng.randint(1, 5) // 100)
            elif kind != "deposit" and roll < cfg.late_rate + cfg.overpaid_rate + cfg.partial_rate:
                anomaly = "partial"
                pay_amount = max(1, amount * rng.randint(50, 90) // 100)
            pay_date = inv.date + delay
            if pay_date > cfg.now:
                continue  # not paid yet as of `now`
            payments.append(
                Payment(
                    ref=f"PAY-{inv.ref}",
                    invoice_ref=inv.ref,
                    date=pay_date,
                    currency=o.currency,
                    amount_minor=pay_amount,
                    anomaly=anomaly,  # pyright: ignore[reportArgumentType]
                )
            )
    return invoices, payments


def _credit_notes(
    cancels: list[RawRow],
    shifted: dict[int, datetime],
    orders: list[Order],
    invoices: list[Invoice],
    payments: list[Payment],
    product_by_sku: dict[str, Product],
    cfg: TransformConfig,
) -> list[CreditNote]:
    by_invoice: dict[str, list[RawRow]] = defaultdict(list)
    for r in cancels:
        by_invoice[r.invoice].append(r)
    first_invoice: dict[str, datetime] = {}
    for inv in sorted(invoices, key=lambda i: i.date):
        first_invoice.setdefault(inv.order_ref, inv.date)
    # Invariant: per order, sum(credit notes) <= amount paid (data/sanity.py checks it).
    invoice_order = {i.ref: i.order_ref for i in invoices}
    capacity: dict[str, int] = defaultdict(int)
    for pay in payments:
        capacity[invoice_order[pay.invoice_ref]] += pay.amount_minor
    orders_by_buyer: dict[str, list[Order]] = defaultdict(list)
    for o in orders:
        if o.ref in first_invoice:
            orders_by_buyer[o.buyer_ref].append(o)
    result: list[CreditNote] = []
    for number in sorted(by_invoice):
        rows = by_invoice[number]
        buyer_ref = f"B-{rows[0].customer_id}"
        date = min(shifted[id(r)] for r in rows)
        earlier = [o for o in orders_by_buyer.get(buyer_ref, []) if first_invoice[o.ref] < date]
        if not earlier:
            continue
        order = max(earlier, key=lambda o: (o.date_order, o.ref))
        usd = sum(
            product_by_sku[r.stock_code].list_price_usd_minor
            * abs(r.quantity)
            * cfg.wholesale_multiplier
            for r in rows
            if r.stock_code in product_by_sku
        )
        if usd <= 0:
            continue
        amount = min(
            convert_minor(usd, order.currency, cfg.fx),
            order.amount_total_minor,
            capacity[order.ref],
        )
        if amount <= 0:
            continue  # nothing left to credit on this order
        capacity[order.ref] -= amount
        result.append(
            CreditNote(
                ref=f"CN-{number}",
                order_ref=order.ref,
                date=min(date, cfg.now),
                currency=order.currency,
                amount_minor=amount,
                reason=f"cancellation adjustment (D1 {number})",
                source_invoice=number,
            )
        )
    return result


_EQUIPMENT_STEPS: list[tuple[str, str | None, int, str]] = [
    # code, empty indicator, hours relative to departure, location role
    ("GTOT", "EMPTY", -120, "pol"),
    ("STUF", None, -96, "pol"),
    ("GTIN", "LADEN", -48, "pol"),
    ("LOAD", "LADEN", -12, "pol"),
]
_POD_EQUIPMENT_STEPS: list[tuple[str, str | None, int]] = [
    ("DISC", "LADEN", 12),
    ("GTOT", "LADEN", 72),
]


def _logistics(
    orders: list[Order], buyers: dict[str, Buyer], cfg: TransformConfig
) -> tuple[list[Shipment], list[Equipment], list[Event]]:
    shipments: list[Shipment] = []
    equipment: list[Equipment] = []
    events: list[Event] = []
    shipped = [o for o in orders if o.status in _SHIPPED]
    for n, o in enumerate(sorted(shipped, key=lambda o: o.ref), start=1):
        rng = _rng(cfg, o.ref, "ship")
        buyer = buyers[o.buyer_ref]
        # order value in USD minor units
        usd_value = (
            Decimal(o.amount_total_minor)
            / cfg.fx[o.currency]
            / (Decimal(10) ** (minor_units(o.currency) - 2))
        )
        mode = shipment_mode_for(int(usd_value), cfg)
        sea = mode.startswith("SEA")
        if sea:
            carrier, owner = SEA_CARRIERS[rng.randrange(len(SEA_CARRIERS))]
        else:
            carrier = rng.choice(AIR_CARRIERS if mode == "AIR" else EXPRESS_CARRIERS)
            owner = ""
        pod = POD_BY_COUNTRY.get(buyer.country, "NLRTM")
        transit = TRANSIT_DAYS.get(buyer.country, 32) if sea else (2 if mode == "AIR" else 3)
        departure = _ship_date(o) + timedelta(hours=rng.randint(0, 72))
        arrival = departure + timedelta(days=transit)
        bl = f"HLBN{n:08d}"
        ref = f"SHP-{o.so_no}"
        delayed = rng.random() < cfg.delay_rate
        shipments.append(
            Shipment(
                ref=ref,
                order_ref=o.ref,
                bl_number=bl,
                carrier_booking_ref=f"BK{n:08d}",
                carrier=carrier,
                mode=mode,  # pyright: ignore[reportArgumentType]
                pol=POL,
                pod=pod,
                vessel=rng.choice(VESSELS) if sea else f"{carrier} FLIGHT",
                voyage=f"{rng.randint(100, 999)}{'W' if sea else 'A'}",
                delayed=delayed,
            )
        )
        seq = 0

        def add(
            event_type: str,
            code: str,
            classifier: str,
            when: datetime,
            loc: str,
            empty: str | None,
            eq: str | None,
            ref: str = ref,
        ) -> None:
            nonlocal seq
            seq += 1
            events.append(
                Event(
                    ref=f"{ref}-E{seq:03d}",
                    shipment_ref=ref,
                    event_type=event_type,  # pyright: ignore[reportArgumentType]
                    classifier=classifier,  # pyright: ignore[reportArgumentType]
                    code=code,
                    event_datetime=when,
                    location=loc,
                    empty_indicator=empty,  # pyright: ignore[reportArgumentType]
                    equipment_ref=eq,
                )
            )

        containers: list[str] = []
        if sea:
            count = (
                1
                if mode == "SEA_LCL"
                else 1 + min(2, int(usd_value // (cfg.sea_fcl_min_usd_minor * 2)))
            )
            for k in range(1, count + 1):
                first10 = f"{owner}{rng.randint(0, 999_999):06d}"
                number = f"{first10}{iso6346_check_digit(first10)}"
                eq_ref = f"{ref}-C{k}"
                sizes: list[Literal["22G1", "45G1"]] = ["22G1", "45G1"]
                iso_code: Literal["22G1", "42G1", "45G1"] = (
                    "42G1" if mode == "SEA_LCL" else rng.choice(sizes)
                )
                equipment.append(
                    Equipment(
                        ref=eq_ref,
                        shipment_ref=ref,
                        container_number=number,
                        iso_equipment_code=iso_code,
                    )
                )
                containers.append(eq_ref)
        for eq_ref in containers:
            for code, empty, hours, _ in _EQUIPMENT_STEPS:
                add("EQUIPMENT", code, "PLN", departure + timedelta(hours=hours), POL, empty,
                    eq_ref)  # fmt: skip
        add("TRANSPORT", "DEPA", "PLN", departure, POL, None, None)
        add("TRANSPORT", "ARRI", "PLN", arrival, pod, None, None)
        if delayed:
            late = arrival + timedelta(days=rng.randint(2, 6))
            add("TRANSPORT", "ARRI", "EST", late, pod, None, None)
        for eq_ref in containers:
            for code, empty, hours in _POD_EQUIPMENT_STEPS:
                add("EQUIPMENT", code, "PLN", arrival + timedelta(hours=hours), pod, empty,
                    eq_ref)  # fmt: skip
    return shipments, equipment, events


def _documents(
    orders: list[Order], shipments: list[Shipment], events: list[Event]
) -> list[Document]:
    departure = {e.shipment_ref: e.event_datetime for e in events if e.code == "DEPA"}
    ship_by_order = {s.order_ref: s for s in shipments}
    docs: list[Document] = []
    for o in orders:
        if o.status == "CANCELLED":
            continue
        docs.append(Document(ref=f"DOC-{o.so_no}-PI", order_ref=o.ref, doc_type="PI",
                             number=f"PI-{o.so_no}", issued_at=o.date_order))  # fmt: skip
        shipment = ship_by_order.get(o.ref)
        if shipment is None:
            continue
        at = departure[shipment.ref]
        for kind in ("CI", "PL", "BL_COPY", "COO"):
            number = shipment.bl_number if kind == "BL_COPY" else f"{kind}-{o.so_no}"
            docs.append(Document(ref=f"DOC-{o.so_no}-{kind}", order_ref=o.ref,
                                 doc_type=kind, number=number, issued_at=at))  # fmt: skip
    return docs


# ---------------------------------------------------------------------------- output


def _line(record: BaseModel) -> str:
    return json.dumps(record.model_dump(mode="json"), sort_keys=True, ensure_ascii=False)


def write_build(out: dict[str, list[SeedRecord]], build_dir: Path,
                cfg: TransformConfig | None = None) -> dict[str, Any]:  # fmt: skip
    cfg = cfg or TransformConfig()
    build_dir.mkdir(parents=True, exist_ok=True)
    counts: dict[str, int] = {}
    shas: dict[str, str] = {}
    for stem in sorted(out):
        records = sorted(out[stem], key=lambda r: r.ref)
        data = "".join(_line(r) + "\n" for r in records).encode("utf-8")
        (build_dir / f"{stem}.jsonl").write_bytes(data)
        counts[stem] = len(records)
        shas[stem] = hashlib.sha256(data).hexdigest()
    manifest: dict[str, Any] = {
        "seed": cfg.seed,
        "counts": counts,
        "sha256": shas,
        "config": {
            "now": cfg.now.isoformat(),
            "inflation": str(cfg.inflation),
            "gbp_usd": str(cfg.gbp_usd),
            "n_products": cfg.n_products,
            "n_buyers": cfg.n_buyers,
            "max_orders": cfg.max_orders,
            "fx": {k: str(v) for k, v in sorted(cfg.fx.items())},
        },
    }
    text = json.dumps(manifest, sort_keys=True, indent=2) + "\n"
    (build_dir / "manifest.json").write_text(text, encoding="utf-8")
    return manifest


def load_hs_map(path: Path = HERE / "hs_map.yaml") -> dict[str, str]:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    return {str(k): str(v) for k, v in raw.items()}


def _cell_int(value: object) -> int:
    """Spreadsheet cell (int, float or numeric string) → int."""
    if isinstance(value, bool):
        raise TypeError("boolean cell where a number was expected")
    if isinstance(value, int):
        return value
    if isinstance(value, float | str):
        return int(Decimal(str(value)))
    raise TypeError(f"expected a numeric cell, got {type(value).__name__}")


def read_online_retail(xlsx: Path, sheets: Sequence[str]) -> Iterator[RawRow]:
    """Stream D1 rows from the xlsx (python-calamine)."""
    from python_calamine import CalamineWorkbook

    workbook = CalamineWorkbook.from_path(str(xlsx))
    for sheet in sheets:
        rows = workbook.get_sheet_by_name(sheet).to_python()
        header = [str(h) for h in rows[0]]
        idx = {name: header.index(name) for name in header}
        for row in rows[1:]:
            cid = row[idx["Customer ID"]]
            when = row[idx["InvoiceDate"]]
            if not isinstance(when, datetime):
                continue
            yield RawRow(
                invoice=str(row[idx["Invoice"]]),
                stock_code=stock_code_from_cell(row[idx["StockCode"]]),
                description=str(row[idx["Description"]] or "").strip(),
                quantity=_cell_int(row[idx["Quantity"]]),
                invoice_date=when,
                price=Decimal(str(row[idx["Price"]])),
                customer_id=str(_cell_int(cid)) if cid not in (None, "") else None,
                country=str(row[idx["Country"]]),
            )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", type=Path, default=HERE / "raw")
    parser.add_argument("--out", type=Path, default=HERE / "build")
    args = parser.parse_args()
    sources = yaml.safe_load((HERE / "sources.yaml").read_text(encoding="utf-8"))
    src = sources["online_retail_ii"]
    xlsx = args.raw / src["member"]
    cfg = TransformConfig()
    out = transform(read_online_retail(xlsx, src["sheets"]), cfg, load_hs_map())
    manifest = write_build(out, args.out, cfg)
    print(json.dumps(manifest["counts"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
