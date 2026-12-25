"""infra/compose.prod.yml (M9.1): promises of the public stack that a change could break."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

REPO = Path(__file__).resolve().parents[3]
TEXT = (REPO / "infra" / "compose.prod.yml").read_text(encoding="utf-8")
SERVICES: dict[str, dict[str, Any]] = yaml.safe_load(TEXT)["services"]


def test_the_memory_limits_add_up_to_at_most_3_gb() -> None:
    limits = {name: body["mem_limit"] for name, body in SERVICES.items()}
    assert all(body["memswap_limit"] == limits[name] for name, body in SERVICES.items())
    assert sum(int(limit.removesuffix("m")) for limit in limits.values()) <= 3072


def test_only_caddy_has_ports_and_a_way_out() -> None:
    assert [name for name, body in SERVICES.items() if "ports" in body] == ["caddy"]
    other = {n: b["networks"] for n, b in SERVICES.items() if b["networks"] != ["inside"]}
    assert other == {
        "caddy": ["front", "outside"],
        "console": ["front"],  # it cannot reach the database, the mailbox or the tool server
        "api": ["front", "inside"],
    }
    networks = yaml.safe_load(TEXT)["networks"]
    assert networks["inside"] == networks["front"] == {"internal": True}
    assert all("${" in port and "127.0.0.1" in port for port in SERVICES["caddy"]["ports"])


def test_no_key_only_the_word_that_one_is_set() -> None:
    lines = [line.strip() for line in TEXT.splitlines() if "ANTHROPIC" in line]
    assert lines == ["HARBORLINE_ANTHROPIC_KEY_PRESENT: ${ANTHROPIC_API_KEY:+yes}"]
    for name in ("api", "worker", "commerce-mcp", "logistics-mock", "reset"):
        assert "HARBORLINE_ANTHROPIC_KEY_PRESENT" in SERVICES[name]["environment"], name


def test_the_signing_key_is_in_the_api_only_and_the_superuser_in_the_reset_only() -> None:
    having = [n for n, body in SERVICES.items() if "approval_signing_key.pem" in str(body)]
    assert having == ["api"]
    superuser = [n for n, body in SERVICES.items() if "${POSTGRES_PASSWORD" in str(body)]
    assert superuser == ["reset", "db-init", "postgres"]


def test_third_party_images_are_pinned_by_digest() -> None:
    for name, body in SERVICES.items():
        assert "@sha256:" in body["image"] or "harborline/" in body["image"], name
