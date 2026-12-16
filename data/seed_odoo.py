"""Seed Odoo (and logistics-mock) from seed JSONL; write `data/seed_manifest.json`.

contracts/erp-integration.md §8: historical bulk seeding runs as an `odoo shell` script inside
the container (`scripts/odoo/seed_shell.py`, idempotent by `x_seed_ref`); the agent runtime
still talks JSON-2 only. The manifest holds counts and checksums only (no ids, no timestamps),
so two runs of `make seed` produce identical bytes.

    python data/seed_odoo.py --build data/build [--docs data/build/docs] [--logistics]
        [--advance-to 2026-12-09T00:00:00Z] [--manifest data/seed_manifest.json]
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from sanity import check_build

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = [
    "docker",
    "compose",
    "--env-file",
    ".env",
    "-f",
    "infra/compose.dev.yml",
    "--profile",
    "erp",
]
SHELL_SCRIPT = ROOT / "scripts/odoo/seed_shell.py"
CONTAINER_DIR = "/tmp/hl_seed"  # noqa: S108 - path inside the Odoo container
ODOO_CONF = "/tmp/odoo.conf"  # noqa: S108 - written by the container entrypoint

Run = Callable[..., Any]


class SeedError(RuntimeError):
    """Seeding failed; messages never carry raw shell output (it may contain data)."""


def _json_line(text: str, prefix: str) -> dict[str, int]:
    for line in text.splitlines():
        if line.startswith(prefix):
            raw: Any = json.loads(line[len(prefix) :])
            return {str(k): int(v) for k, v in dict(raw).items()}
    raise SeedError(f"seed shell did not report {prefix.rstrip('=')}")


def parse_shell_output(text: str) -> tuple[dict[str, int], dict[str, int]]:
    """(created, totals) from the `HL_SEED_RESULT=` / `HL_SEED_TOTALS=` lines."""
    return _json_line(text, "HL_SEED_RESULT="), _json_line(text, "HL_SEED_TOTALS=")


def build_manifest(
    build_manifest: dict[str, Any], totals: dict[str, int], logistics: dict[str, int]
) -> dict[str, Any]:
    source = {k: build_manifest[k] for k in ("seed", "counts", "sha256") if k in build_manifest}
    return {"source": source, "odoo": dict(totals), "logistics": dict(logistics)}


def write_manifest(path: Path, manifest: dict[str, Any]) -> None:
    path.write_text(json.dumps(manifest, sort_keys=True, indent=2) + "\n", encoding="utf-8")


class SeedRunner:
    def __init__(
        self, compose: Sequence[str], *, run: Run = subprocess.run, db: str = "odoo"
    ) -> None:
        self._compose = list(compose)
        self._run = run
        self._db = db

    def psql_scalar(self, sql: str) -> int:
        proc = self._run(
            [
                *self._compose, "exec", "-T", "postgres",
                "psql", "-U", "postgres", "-d", self._db, "-tA", "-c", sql,
            ],
            check=True,
            capture_output=True,
            text=True,
        )  # fmt: skip
        return int(str(proc.stdout).strip())

    def copy_in(self, service: str, src: Path, dest: str) -> None:
        self._run([*self._compose, "cp", str(src), f"{service}:{dest}"], check=True)

    def exec_in(self, service: str, argv: Sequence[str], *, user: str | None = None) -> str:
        as_user = ["-u", user] if user is not None else []
        proc = self._run(
            [*self._compose, "exec", "-T", *as_user, service, *argv],
            check=True,
            capture_output=True,
            text=True,
        )
        return str(proc.stdout)

    def odoo_shell(self, script: Path, env: dict[str, str]) -> str:
        env_args = [arg for k, v in sorted(env.items()) for arg in ("-e", f"{k}={v}")]
        argv = [
            *self._compose,
            "exec",
            "-T",
            *env_args,
            "odoo",
            "odoo",
            "shell",
            "-c",
            ODOO_CONF,
            "-d",
            self._db,
            "--no-http",
        ]
        proc = self._run(
            argv,
            check=True,
            input=script.read_text(encoding="utf-8"),
            capture_output=True,
            text=True,
        )
        return str(proc.stdout)


SEEDED_ROWS_SQL = (
    "select (select count(*) from sale_order where x_seed_ref is not null) "
    "+ (select count(*) from res_partner where x_seed_ref is not null)"
)


def require_empty_database(runner: SeedRunner) -> None:
    """`make seed` must start from an unseeded database: the seeder skips rows that already
    exist, so a used database would be marked and dumped as if it were fresh."""
    found = runner.psql_scalar(SEEDED_ROWS_SQL)
    if found > 0:
        raise SeedError(
            f"database already holds {found} seeded rows; run `make odoo-fresh` before `make seed`"
        )


def seed_odoo(runner: SeedRunner, build: Path, docs: Path | None, label: str) -> dict[str, int]:
    # Refuse a build that breaks an invariant (e.g. credit notes above what was paid) before
    # anything is sent to Odoo.
    violations = check_build(build)
    if violations:
        shown = "; ".join(violations[:5]) + (" ..." if len(violations) > 5 else "")
        raise SeedError(f"build fails the sanity check ({len(violations)}): {shown}")
    # `docker cp` leaves files owned by root and the services run unprivileged: clean up as root.
    runner.exec_in(
        "odoo", ["rm", "-rf", f"{CONTAINER_DIR}/{label}", f"{CONTAINER_DIR}/{label}-docs"], user="0"
    )
    runner.exec_in("odoo", ["mkdir", "-p", CONTAINER_DIR])
    runner.copy_in("odoo", build, f"{CONTAINER_DIR}/{label}")
    env = {"HL_SEED_DIR": f"{CONTAINER_DIR}/{label}"}
    if docs is not None and docs.is_dir():
        runner.copy_in("odoo", docs, f"{CONTAINER_DIR}/{label}-docs")
        env["HL_DOC_DIR"] = f"{CONTAINER_DIR}/{label}-docs"
    try:
        out = runner.odoo_shell(SHELL_SCRIPT, env)
    except subprocess.CalledProcessError as exc:
        tail = "\n".join(str(exc.stderr or "").splitlines()[-15:])
        print(tail, file=sys.stderr)
        raise SeedError(f"odoo shell exited with {exc.returncode}") from None
    for line in out.splitlines():
        if line.startswith("[seed "):
            print(line, file=sys.stderr)
    created, totals = parse_shell_output(out)
    print(f"odoo: created {created}", file=sys.stderr)
    return totals


def seed_logistics(runner: SeedRunner, build: Path, advance_to: str | None) -> dict[str, int]:
    dest = f"{CONTAINER_DIR}/logistics"
    runner.exec_in("logistics-mock", ["rm", "-rf", dest], user="0")
    runner.exec_in("logistics-mock", ["mkdir", "-p", CONTAINER_DIR])
    runner.copy_in("logistics-mock", build, dest)
    runner.exec_in("logistics-mock", ["python", "-m", "logistics_mock.load", dest])
    if advance_to:
        code = (
            "import json,sys,urllib.request;"
            "r=urllib.request.urlopen(urllib.request.Request("
            f"'http://127.0.0.1:8070/v1/sim/advance?to={advance_to}',method='POST'),timeout=60);"
            "print(r.read().decode())"
        )
        runner.exec_in("logistics-mock", ["python", "-c", code])
    counts: dict[str, int] = {}
    for name in ("shipments", "equipment", "events"):
        path = build / f"{name}.jsonl"
        counts[name] = (
            sum(1 for line in path.open(encoding="utf-8") if line.strip()) if path.exists() else 0
        )
    return counts


def describe_process_error(exc: subprocess.CalledProcessError) -> str:
    """One line naming the program, its exit code and the first non-empty stderr line.

    stdout is never included: it may carry seeded data (e.g. psql query results).
    """
    cmd: list[str] = [str(c) for c in exc.cmd] if isinstance(exc.cmd, list | tuple) else []
    if not cmd:
        cmd = str(exc.cmd).split()
    program = next((c for c in cmd if c in ("psql", "odoo")), cmd[0] if cmd else "command")
    message = f"{program} exited with {exc.returncode}"
    stderr = exc.stderr.decode(errors="replace") if isinstance(exc.stderr, bytes) else exc.stderr
    first = next((ln.strip() for ln in str(stderr or "").splitlines() if ln.strip()), "")
    return f"{message}: {first}" if first else message


def main(argv: list[str] | None = None) -> int:
    try:
        return _main(argv)
    except SeedError as exc:
        print(f"seed: error: {exc}", file=sys.stderr)
    except subprocess.CalledProcessError as exc:
        print(f"seed: error: {describe_process_error(exc)}", file=sys.stderr)
    return 1


def _main(argv: list[str] | None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build", type=Path, default=ROOT / "data/build")
    parser.add_argument("--docs", type=Path, default=None)
    parser.add_argument("--label", default="build")
    parser.add_argument("--logistics", action="store_true")
    parser.add_argument("--require-empty", action="store_true")
    parser.add_argument("--advance-to", default=None)
    parser.add_argument("--manifest", type=Path, default=None)
    args = parser.parse_args(argv)
    os.chdir(ROOT)
    runner = SeedRunner(COMPOSE, db=os.environ.get("ODOO_DB", "odoo"))
    if args.require_empty:
        require_empty_database(runner)
    totals = seed_odoo(runner, args.build, args.docs, args.label)
    logistics = seed_logistics(runner, args.build, args.advance_to) if args.logistics else {}
    if args.manifest is not None:
        source = json.loads((args.build / "manifest.json").read_text(encoding="utf-8"))
        write_manifest(args.manifest, build_manifest(source, totals, logistics))
        print(f"manifest: {args.manifest}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
