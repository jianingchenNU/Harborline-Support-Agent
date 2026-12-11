"""`make odoo-bootstrap`: install Odoo modules, set up the integration user, rotate its API key.

Runs inside the running `odoo` container (compose profile erp):
1. `odoo -i <modules> --stop-after-init --no-http` (modules from scripts/odoo/modules.txt;
   plus `-u harborline_trade` once the addon exists);
2. `odoo shell` with scripts/odoo/bootstrap_shell.py (private ORM methods; not JSON-2).
The key goes to .secrets/odoo_api_key (0600) and its expiry to .secrets/odoo_api_key.expires.
The key is never printed; on failure, output is shown with key lines removed.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ["docker", "compose", "--env-file", ".env", "-f", "infra/compose.dev.yml"]
CONF = "/tmp/odoo.conf"  # written by the container entrypoint (contains db_password)  # noqa: S108
SECRETS = ROOT / ".secrets"


def _redact(text: str) -> str:
    return "\n".join(
        "HL_API_KEY=<redacted>" if line.startswith("HL_API_KEY=") else line
        for line in text.splitlines()
    )


def _exec(args: list[str], *, stdin: str | None = None) -> str:
    cmd = [*COMPOSE, "exec", "-T", "odoo", *args]
    proc = subprocess.run(  # noqa: S603
        cmd, cwd=ROOT, input=stdin, capture_output=True, text=True, check=False
    )
    if proc.returncode != 0:
        print(_redact(proc.stdout)[-4000:], file=sys.stderr)
        print(_redact(proc.stderr)[-4000:], file=sys.stderr)
        raise SystemExit(f"failed: {' '.join(args[:3])} … (exit {proc.returncode})")
    return proc.stdout


def main() -> int:
    db = os.environ.get("ODOO_DB", "odoo")
    modules = [
        m.strip()
        for m in (ROOT / "scripts/odoo/modules.txt").read_text(encoding="utf-8").splitlines()
        if m.strip()
    ]
    key_only = "--key-only" in sys.argv[1:]  # after make reset-odoo: only re-issue the key
    base = ["odoo", "-c", CONF, "-d", db, "--no-http", "--stop-after-init"]
    if not key_only:
        print(f"installing modules: {', '.join(modules)}", file=sys.stderr)
        _exec([*base, "-i", ",".join(modules)])
        if (ROOT / "services/odoo-addons/harborline_trade/__manifest__.py").exists():
            print("installing/upgrading harborline_trade", file=sys.stderr)
            _exec([*base, "-i", "harborline_trade", "-u", "harborline_trade"])
    shell = (ROOT / "scripts/odoo/bootstrap_shell.py").read_text(encoding="utf-8")
    out = _exec(["odoo", "shell", "-c", CONF, "-d", db, "--no-http"], stdin=shell)
    values = dict(line.split("=", 1) for line in out.splitlines() if line.startswith("HL_API_KEY"))
    key, expires = values.get("HL_API_KEY"), values.get("HL_API_KEY_EXPIRES")
    if not key or not expires:
        print(_redact(out)[-4000:], file=sys.stderr)
        raise SystemExit("bootstrap shell did not return an API key")
    SECRETS.mkdir(mode=0o700, exist_ok=True)
    for name, value in (("odoo_api_key", key), ("odoo_api_key.expires", expires)):
        path = SECRETS / name
        path.touch(mode=0o600, exist_ok=True)
        path.chmod(0o600)
        path.write_text(value + "\n", encoding="utf-8")
    # The running server keeps the registry it loaded at start; restart it so models added by
    # the module installs above are served over JSON-2.
    if not key_only:
        print("restarting odoo to reload the registry", file=sys.stderr)
        subprocess.run([*COMPOSE, "up", "-d", "--wait", "--force-recreate", "odoo"], check=True)  # noqa: S603
    print(f"ok: integration user ready; API key written to .secrets/ (expires {expires})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
