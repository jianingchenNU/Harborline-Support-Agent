"""Download pinned datasets into data/raw/ and verify sha256 (data.md §1-2, task M1.2).

Usage: uv run python data/download.py   (idempotent: skips files whose checksum matches)
Raw data is git-ignored and never committed.
"""

from __future__ import annotations

import hashlib
import sys
import zipfile
from pathlib import Path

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


def main() -> int:
    RAW.mkdir(parents=True, exist_ok=True)
    sources = yaml.safe_load((HERE / "sources.yaml").read_text(encoding="utf-8"))
    src = sources["online_retail_ii"]
    archive = RAW / "online_retail_ii.zip"
    fetch(src["url"], archive, src["sha256"])
    member = RAW / src["member"]
    if not member.exists():
        with zipfile.ZipFile(archive) as zf:
            zf.extract(src["member"], RAW)
    print(f"ok: {member.relative_to(HERE.parent)}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
