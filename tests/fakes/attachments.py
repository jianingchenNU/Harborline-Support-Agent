"""Loader for the binary fixtures under tests/fixtures/attachments."""

from __future__ import annotations

from pathlib import Path

ATTACHMENTS_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "attachments"


def fixture_bytes(name: str) -> bytes:
    return (ATTACHMENTS_DIR / name).read_bytes()
