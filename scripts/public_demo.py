"""What the public demo needs besides its images (M9.1).

    python -m scripts.public_demo bundle <dir>  # <dir>/bundle, <dir>/state, files of infra/public
    python -m scripts.public_demo key-check     # exit 1 when ANTHROPIC_API_KEY is set here

The bundle is made on this machine and copied to the server: the demo database as a dump (the
template of `make demo`, the example that needs two keys, and one token row for each of the two
accounts, whose token is thrown away here), the ERP rows of the four demo buyers, the four mails,
the recorded answers and the stored searches. No data set and no secret is in it.
"""

from __future__ import annotations

import argparse
import asyncio
import email
import email.policy
import hashlib
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Iterable, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from scripts import demo_db

REPO = Path(__file__).resolve().parents[1]
DEMO_DIR = REPO / "evals" / "demo"
SEARCH_DIR = DEMO_DIR / "search"
CASSETTES = REPO / "evals" / "cassettes"
VISITOR_ACCOUNTS = ("demo-sam@harborline.example", "demo-fei@harborline.example")
TOKEN_LABEL = "public-demo"  # noqa: S105  # api.public_demo.TOKEN_LABEL
STACK_FILES = ("Caddyfile", "init-db.sh", "make-secrets.sh")
# seed file -> the field that names its order
BY_ORDER = {
    "order_lines": "order_ref",
    "invoices": "order_ref",
    "credit_notes": "order_ref",
    "documents": "order_ref",
    "shipments": "order_ref",
}


def seed_rows(seed_dir: Path, buyers: Iterable[str]) -> dict[str, list[dict[str, Any]]]:
    """The ERP rows of these buyers and of their orders; of no other buyer."""
    wanted = set(buyers)
    rows = {name: demo_db.seed_rows(seed_dir / f"{name}.jsonl") for name in BY_ORDER}
    orders = [
        o for o in demo_db.seed_rows(seed_dir / "orders.jsonl") if o.get("buyer_ref") in wanted
    ]
    refs = {o["ref"] for o in orders}
    out = {name: [r for r in rows[name] if r.get(key) in refs] for name, key in BY_ORDER.items()}
    invoices = {i["ref"] for i in out["invoices"]}
    products = {line["product_ref"] for line in out["order_lines"]}
    out["orders"] = orders
    for name, key, keep in (
        ("payments", "invoice_ref", invoices),
        ("products", "ref", products),
        ("buyers", "ref", wanted),
        ("contacts", "buyer_ref", wanted),
    ):
        found = demo_db.seed_rows(seed_dir / f"{name}.jsonl")
        out[name] = [r for r in found if r.get(key) in keep]
    out["fx_rates"] = demo_db.seed_rows(seed_dir / "fx_rates.jsonl")
    return out


def _mails(target: Path) -> None:
    for case in json.loads((DEMO_DIR / "cases.json").read_text(encoding="utf-8"))["cases"]:
        raw = (DEMO_DIR / case["eml"]).read_bytes()
        mail = email.message_from_bytes(raw, policy=email.policy.default)
        del mail["Message-ID"]
        mail["Message-ID"] = f"<{case['id']}@demo.harborline.example>"
        (target / f"{case['id']}.eml").write_bytes(mail.as_bytes())


def _cassettes(target: Path) -> None:
    for path in CASSETTES.glob("*/*.json"):
        if json.loads(path.read_text(encoding="utf-8")).get("suite") == "demo":
            (target / path.parent.name).mkdir(exist_ok=True)
            shutil.copyfile(path, target / path.parent.name / path.name)


async def _example(url: str) -> None:
    from common.db import create_engine
    from evals.demo.console import create_example
    from evals.demo.record import demo_clock

    engine = create_engine(url, hide_parameters=True)
    try:
        await create_example(engine, demo_clock())
    finally:
        await engine.dispose()


def _database(target: Path) -> None:
    ex = demo_db.DockerPsql()
    demo_db.reset(ex)
    env = demo_db.child_environment(os.environ, demo_db.host_urls(), demo_db.DEMO_DATABASE)
    demo_db.verify_databases(env, demo_db.DEMO_DATABASE)
    demo_db.run_inline("example", lambda: asyncio.run(_example(env["DATABASE_URL"])))
    for account in VISITOR_ACCOUNTS:  # run_step throws the output away, so nobody has the token
        issue = [sys.executable, "scripts/users.py", "issue-token", "--email", account]
        demo_db.run_step("token row", [*issue, "--label", TOKEN_LABEL, "--days", "30"], env)
    with target.open("wb") as fh:
        done = subprocess.run(  # noqa: S603  # fixed argv
            ex.command("pg_dump", "-U", "postgres", "-Fc", "-d", demo_db.DEMO_DATABASE),
            stdout=fh,
            check=False,
            timeout=300,
        )
    if done.returncode != 0:
        raise demo_db.StepFailed("step failed: pg_dump")


def _version(bundle: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(p for p in bundle.rglob("*") if p.is_file()):
        digest.update(path.relative_to(bundle).as_posix().encode() + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def _commit() -> str:
    """The commit this is made from, `-changed` with uncommitted changes: deploy_public.sh takes a
    bundle only for exactly its commit."""

    def git(*argv: str) -> str:
        done = subprocess.run(  # noqa: S603  # fixed argv
            ["git", *argv],  # noqa: S607
            cwd=REPO,
            capture_output=True,
            text=True,
            check=True,
        )
        return done.stdout.strip()

    return git("rev-parse", "HEAD") + ("-changed" if git("status", "--porcelain") else "")


def bundle(directory: Path, seed_dir: Path) -> None:
    for name in ("state",):
        (directory / name).mkdir(parents=True, exist_ok=True)
    for name in STACK_FILES:
        shutil.copy(REPO / "infra" / "public" / name, directory / name)
    new = directory / "bundle.new"
    shutil.rmtree(new, ignore_errors=True)  # left by a run that was stopped
    for name in ("seed", "mails", "cassettes"):
        (new / name).mkdir(parents=True)
    shutil.copytree(SEARCH_DIR, new / "search")
    shutil.copyfile(REPO / "evals" / "ledger" / "prices.yaml", new / "prices.yaml")
    for name, rows in seed_rows(seed_dir, demo_db.DEMO_BUYERS).items():
        demo_db.write_jsonl(new / "seed" / f"{name}.jsonl", rows)
    _mails(new / "mails")
    _cassettes(new / "cassettes")
    _database(new / "demo.dump")
    (new / "VERSION").write_text(_version(new) + "\n", encoding="utf-8")
    (new / "COMMIT").write_text(_commit() + "\n", encoding="utf-8")  # after VERSION: not data
    old = directory / "bundle"
    shutil.rmtree(old, ignore_errors=True)  # this script's own output of the last time
    new.rename(old)
    size = sum(p.stat().st_size for p in old.rglob("*") if p.is_file())
    made = datetime.now().astimezone().strftime("%H:%M")
    print(f"public_demo: {old} is ready ({size / 1e6:.1f} MB, {made})")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m scripts.public_demo")
    sub = parser.add_subparsers(dest="command", required=True)
    b = sub.add_parser("bundle")
    b.add_argument("directory", type=Path)
    b.add_argument("--seed-dir", type=Path, default=demo_db.SEED_DIR)
    sub.add_parser("key-check")
    args = parser.parse_args(argv)
    if args.command == "key-check":
        if os.environ.get("ANTHROPIC_API_KEY"):
            print("the public demo does not start while ANTHROPIC_API_KEY is set (unset it first)")
            return 1
        return 0
    try:
        bundle(args.directory, args.seed_dir)
    except demo_db.StepFailed as exc:
        print(f"public_demo: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
