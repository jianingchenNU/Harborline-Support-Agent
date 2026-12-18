"""CLI of rag.ingest (`python -m rag.ingest --kb-dir kb`, used by `make kb-ingest`). No TEI."""

from __future__ import annotations

import subprocess
import sys

from fakes.embedder import rag_module


def test_main_exists() -> None:
    assert callable(rag_module("ingest").main)


def test_help_exits_zero() -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "rag.ingest", "--help"],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "--kb-dir" in proc.stdout
