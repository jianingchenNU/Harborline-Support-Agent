"""Download pinned datasets into data/raw/ and verify sha256 (data.md §1-2, task M1.2).

Usage: uv run python data/download.py [SOURCE...]   (idempotent: skips files whose checksum
matches; default source: online_retail_ii; `bitext` fetches D2 for evals/bitext/sample.py)
Raw data is git-ignored and never committed.
"""

from __future__ import annotations

import hashlib
import sys
import zipfile
from pathlib import Path
from typing import Any

import httpx
import yaml

HERE = Path(__file__).resolve().parent
RAW = HERE / "raw"


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def fetch(url: str, dest: Path, expected_sha256: str) -> None:
    if dest.exists() and sha256_of(dest) == expected_sha256:
        return
    tmp = dest.with_suffix(dest.suffix + ".part")
    with (
        httpx.stream("GET", url, follow_redirects=True, timeout=120.0) as resp,
        tmp.open("wb") as fh,
    ):
        resp.raise_for_status()
        for chunk in resp.iter_bytes():
            fh.write(chunk)
    actual = sha256_of(tmp)
    if actual != expected_sha256:
        tmp.unlink()
        raise SystemExit(f"checksum mismatch for {url}: {actual} != {expected_sha256}")
    tmp.replace(dest)


def fetch_online_retail(sources: dict[str, Any]) -> Path:
    src = sources["online_retail_ii"]
    archive = RAW / "online_retail_ii.zip"
    fetch(src["url"], archive, src["sha256"])
    member = RAW / src["member"]
    if not member.exists():
        with zipfile.ZipFile(archive) as zf:
            zf.extract(src["member"], RAW)
    return member


def fetch_bitext(sources: dict[str, Any]) -> Path:
    """The Bitext CSV (D2) into its own directory; only the samples built from it are committed."""
    src = sources["bitext_customer_support"]
    dest = RAW / src["dest"]
    dest.parent.mkdir(parents=True, exist_ok=True)
    fetch(src["url"], dest, src["sha256"])
    return dest


FETCHERS = {"online_retail_ii": fetch_online_retail, "bitext": fetch_bitext}
DEFAULT = ("online_retail_ii",)  # what `make data` needs; `bitext` only to rebuild the samples


def main(argv: list[str] | None = None) -> int:
    names = (sys.argv[1:] if argv is None else argv) or list(DEFAULT)
    unknown = [n for n in names if n not in FETCHERS]
    if unknown:
        print(f"unknown source(s) {unknown}; known: {sorted(FETCHERS)}", file=sys.stderr)
        return 2
    RAW.mkdir(parents=True, exist_ok=True)
    sources = yaml.safe_load((HERE / "sources.yaml").read_text(encoding="utf-8"))
    for name in names:
        path = FETCHERS[name](sources)
        print(f"ok: {path.relative_to(HERE.parent)}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
