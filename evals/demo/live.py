"""The last step of `make demo-live`: the sign-in file and what to do. It posts no mail and calls no
model. Run by the Makefile on the demo database (`scripts/demo_db.py run`)."""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Sequence
from pathlib import Path

from sqlalchemy import text

from common.config import get_settings
from common.db import create_engine
from evals.demo.console import write_access_file
from evals.demo.driver import DEMO_DATABASE


async def prepare(database_url: str, *, file: Path, address: str) -> None:
    engine = create_engine(database_url, hide_parameters=True)
    try:
        async with engine.connect() as conn:
            name = (await conn.execute(text("SELECT current_database()"))).scalar_one()
        if name != DEMO_DATABASE:
            raise RuntimeError(f"make demo-live works on {DEMO_DATABASE} only, not on {name!r}")
        await write_access_file(engine, file, address)
    finally:
        await engine.dispose()


def introduction(address: str, file: Path, mailbox: str) -> list[str]:
    return [
        "",
        "LIVE MODE IS ON: real models answer, and that costs money (at most USD 0.50 per UTC day).",
        f"Open {address} (localhost, not 127.0.0.1: sign-in needs it).",
        f"Access tokens of Sam, Fei, Lee and Cora, for this demo only: {file.absolute()}",
        "Then choose “Write as a buyer”. docs/demo.md says what to try.",
        f"The replies arrive in the test mailbox: {mailbox}",
        "To end live mode: make up (the dev stack), make demo, or make down.",
        "",
    ]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m evals.demo.live", allow_abbrev=False)
    parser.add_argument("--console", required=True)
    parser.add_argument("--console-file", type=Path, required=True)
    parser.add_argument("--mailpit-url", default="http://127.0.0.1:18025")
    args = parser.parse_args(argv)
    url = get_settings().database_url.get_secret_value()
    asyncio.run(prepare(url, file=args.console_file, address=args.console))
    print("\n".join(introduction(args.console, args.console_file, args.mailpit_url)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
