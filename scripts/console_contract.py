"""Write `specs/001-support-agent/contracts/openapi-console.json` (make console-contract).

    python -m scripts.console_contract           write the file
    python -m scripts.console_contract --check   exit 1 when the file differs from the models

No server, no database, no setting is needed.
"""

from __future__ import annotations

import sys
from pathlib import Path

from api.console.contract import contract_text

CONTRACT = (
    Path(__file__).resolve().parents[1]
    / "specs"
    / "001-support-agent"
    / "contracts"
    / "openapi-console.json"
)


def main(argv: list[str]) -> int:
    wanted = contract_text()
    if argv == ["--check"]:
        if CONTRACT.is_file() and CONTRACT.read_text(encoding="utf-8") == wanted:
            return 0
        print(f"{CONTRACT.name} differs from the models: make console-contract", file=sys.stderr)
        return 1
    if argv:
        print(__doc__, file=sys.stderr)
        return 2
    CONTRACT.write_text(wanted, encoding="utf-8")
    print(f"written: {CONTRACT.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
