# ruff: noqa: PT018, PT011, E501, SIM300
"""M6.4, owner ruling 2026-12-21: `make demo` runs on its own database (`scripts/demo_db.py`).

Interface fixed here for the implementer (names are the contract; the script is loaded by path):
- `DEMO_DATABASE == "harborline_demo"`, `TEMPLATE_DATABASE == "harborline_demo_template"`.
- `checked_name(name) -> str`: returns `name` only for those two constants; anything else
  (case, whitespace, quotes, semicolons, other databases) raises ValueError before any SQL.
  `ALLOWED` is the frozenset of the two; every function that creates or drops takes
  `allowed=ALLOWED` so the integration test can inject its own throwaway names.
- An executor has `run(database, sql)` (ONE statement per call) and `scalar(database, sql)`;
  `DockerPsql()` is the real one (superuser through `docker compose exec -T postgres psql`).
- `create_database(ex, name, *, template=None, allowed=ALLOWED)`, `drop_database(ex, name, *,
  allowed=ALLOWED)`, `reset(ex, *, demo=DEMO_DATABASE, template=TEMPLATE_DATABASE,
  allowed=ALLOWED)`, `ensure_template(ex, build, fingerprint, *, template=TEMPLATE_DATABASE,
  allowed=ALLOWED) -> bool` (True when it rebuilt; `build()` is a no-argument callable).
  Creating and dropping run against the maintenance database `postgres`. The template's
  fingerprint is read with `ex.scalar` (None: no comment) and written LAST with
  `COMMENT ON DATABASE <template> IS '<fingerprint>'`.
- `database_url(url, database) -> str`: only the database name changes.
- `child_environment(environ, urls, database) -> dict`: `urls` maps DATABASE_URL, MCP_DATABASE_URL,
  LOGISTICS_DATABASE_URL, CHECKPOINT_DATABASE_URL (those that exist) and VALKEY_URL to the
  settings' values; the result is `environ` plus each of them re-pointed (only the database name;
  for the demo database VALKEY_URL gets database number 2).
- `fingerprint(root, seed_dir) -> str`.
- `DEMO_BUYERS` (B-12931, B-17873, B-16923, B-16353), `SIM_CLOCK == "2026-12-09T00:00:00Z"`,
  `logistics_rows(seed_dir, buyers) -> {"shipments", "equipment", "events": [raw jsonl dicts]}`:
  every shipment of every order of those buyers (orders.jsonl buyer_ref, shipments.jsonl
  order_ref), with all of its equipment and events; nothing of other buyers. The fingerprint
  covers these rows (owner/coordinator correction: 47 orders, 43 shipments in data/build).
- `run_step(name, argv, env) -> None` raises `StepFailed` (text: the step name and exception type
  only) and echoes no output of the child.
"""

from __future__ import annotations

import ast
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from sqlalchemy.engine import make_url

from fakes.m64_demo_db import (
    BOOTSTRAP,
    DEMO,
    SCRIPT,
    TEMPLATE,
    FakeExecutor,
    bootstrap_connect_roles,
    bootstrap_role_settings,
    demo_db,
    normal,
)
from fakes.m64_env import REPO, write_demo_seed

PASSWORD = "s3cret-Pw-NEVER-SHOWN"
URL = f"postgresql+asyncpg://app:{PASSWORD}@postgres:5432/harborline"

OTHER_NAMES = [
    "harborline",
    "odoo",
    "langfuse",
    "postgres",
    "template0",
    "template1",
    "harborline_migrations_test",
    "Harborline_Demo",
    "HARBORLINE_DEMO",
    " harborline_demo",
    "harborline_demo ",
    "harborline_demo\n",
    '"harborline_demo"',
    "harborline_demo;",
    "harborline_demo; drop database harborline",
    "harborline_demo_template2",
    "harborline_demo_",
    "harborline_demo_template ",
    "",
    "harborline-demo",
]


# --- 1. the name guard ---------------------------------------------------------------------------
def test_the_two_constants_are_the_only_names() -> None:
    m = demo_db()
    assert m.DEMO_DATABASE == DEMO and m.TEMPLATE_DATABASE == TEMPLATE
    assert m.ALLOWED == frozenset({DEMO, TEMPLATE})
    assert m.checked_name(DEMO) == DEMO and m.checked_name(TEMPLATE) == TEMPLATE


@pytest.mark.parametrize("name", OTHER_NAMES)
def test_any_other_name_is_refused(name: str) -> None:
    with pytest.raises(ValueError):
        demo_db().checked_name(name)


@settings(max_examples=300, deadline=None)
@given(name=st.text(max_size=40))
def test_property_only_the_two_names_pass_the_guard(name: str) -> None:
    m = demo_db()
    if name in (DEMO, TEMPLATE):
        assert m.checked_name(name) == name
    else:
        with pytest.raises(ValueError):
            m.checked_name(name)


@settings(max_examples=100, deadline=None)
@given(name=st.text(max_size=40).filter(lambda n: n not in (DEMO, TEMPLATE)))
def test_property_a_refused_name_issues_no_sql(name: str) -> None:
    m = demo_db()
    ex = FakeExecutor()
    with pytest.raises(ValueError):
        m.drop_database(ex, name)
    with pytest.raises(ValueError):
        m.create_database(ex, name)
    with pytest.raises(ValueError):
        m.create_database(ex, DEMO, template=name)
    with pytest.raises(ValueError):
        m.reset(ex, demo=name)
    with pytest.raises(ValueError):
        m.reset(ex, template=name)
    with pytest.raises(ValueError):
        m.ensure_template(ex, lambda: None, "fp", template=name)
    assert ex.calls == []


def test_the_dev_database_cannot_be_dropped_even_with_a_wide_allowlist_for_other_names() -> None:
    m = demo_db()
    ex = FakeExecutor()
    allowed = frozenset({"harborline_demo_it_1", "harborline_demo_template_it_1"})
    with pytest.raises(ValueError):
        m.drop_database(ex, "harborline", allowed=allowed)
    with pytest.raises(ValueError):
        m.reset(ex, demo="harborline", template="harborline_demo_template_it_1", allowed=allowed)
    assert ex.calls == []


def test_drop_database_occurs_in_one_place_behind_the_guard() -> None:
    source = SCRIPT.read_text(encoding="utf-8") if SCRIPT.exists() else ""
    assert source, "scripts/demo_db.py does not exist"
    assert not re.search(r"drop\s+database", source, re.I), "only common.demo_database drops"
    source += (REPO / "packages/common/src/common/demo_database.py").read_text(encoding="utf-8")
    assert len(re.findall(r"drop\s+database", source, re.I)) == 1
    tree = ast.parse(source)
    holders = [
        fn
        for fn in ast.walk(tree)
        if isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef)
        and any(
            isinstance(n, ast.Constant)
            and isinstance(n.value, str)
            and re.search(r"drop\s+database", n.value, re.I)
            for n in ast.walk(fn)
        )
    ]
    assert holders, "DROP DATABASE must be inside a function"
    (fn,) = holders[-1:]
    called = {
        getattr(c.func, "id", getattr(c.func, "attr", ""))
        for c in ast.walk(fn)
        if isinstance(c, ast.Call)
    }
    assert "checked_name" in called, "the DROP sits behind the guard"
    for forbidden in ("delete from", "truncate", "drop table", "drop schema", "drop owned"):
        assert forbidden not in source.lower(), forbidden


def test_force_is_used_only_with_a_checked_name() -> None:
    m = demo_db()
    ex = FakeExecutor()
    m.drop_database(ex, DEMO)
    (db, sql) = ex.calls[0]
    assert db == "postgres"
    assert normal(sql).startswith("drop database")
    assert DEMO in normal(sql) and normal(sql).count(";") <= 1


# --- 2. the connection URL ---------------------------------------------------------------------------
def test_the_derived_url_changes_only_the_database_name() -> None:
    m = demo_db()
    got = m.database_url(URL, DEMO)
    assert make_url(got) == make_url(URL).set(database=DEMO)


@settings(max_examples=100, deadline=None)
@given(
    password=st.text(alphabet="abcXYZ019%@:/?#&=+-._~!$", min_size=1, max_size=20),
    database=st.sampled_from([DEMO, TEMPLATE, "harborline"]),
)
def test_property_only_the_database_changes(password: str, database: str) -> None:
    m = demo_db()
    base = make_url("postgresql+asyncpg://app@postgres:5432/harborline").set(password=password)
    url = base.render_as_string(hide_password=False)
    got = make_url(m.database_url(url, database))
    assert got == base.set(database=database)
    assert got.password == password


def test_a_bad_url_raises_without_the_url_or_the_password() -> None:
    m = demo_db()
    for bad in (f"not a url {PASSWORD}", f"postgresql://app:{PASSWORD}@/", PASSWORD):
        with pytest.raises(Exception) as caught:
            m.database_url(bad, DEMO)
        text = f"{caught.value!s} {caught.value!r}"
        assert PASSWORD not in text, "an exception carried the connection string"


def test_a_failing_step_names_the_step_and_the_exception_type_and_echoes_nothing(
    capfd: pytest.CaptureFixture[str],
) -> None:
    m = demo_db()
    code = f"import sys; print('{PASSWORD}'); print('{PASSWORD}', file=sys.stderr); sys.exit(3)"
    with pytest.raises(m.StepFailed) as caught:
        m.run_step("alembic upgrade (app)", [sys.executable, "-c", code], {"X": PASSWORD})
    text = f"{caught.value!s} {caught.value!r}"
    assert "alembic upgrade (app)" in text and PASSWORD not in text
    out = capfd.readouterr()
    assert PASSWORD not in out.out + out.err


def test_a_step_that_succeeds_runs_with_exactly_the_given_environment() -> None:
    m = demo_db()
    probe = "import os,sys; sys.exit(0 if os.environ.get('M64_PROBE') == '1' else 9)"
    m.run_step("probe", [sys.executable, "-c", probe], {"M64_PROBE": "1"})


def test_the_child_environment_repoints_only_the_database_names() -> None:
    m = demo_db()
    urls = {
        "DATABASE_URL": URL,
        "MCP_DATABASE_URL": f"postgresql+asyncpg://mcp:{PASSWORD}@postgres:5432/harborline",
        "LOGISTICS_DATABASE_URL": f"postgresql+asyncpg://l:{PASSWORD}@postgres:5432/harborline",
        "VALKEY_URL": f"redis://:{PASSWORD}@valkey:6379/1",
    }
    environ = {"PATH": "/bin", "HOME": "/h", "KEEP": "x"}
    got = m.child_environment(environ, urls, DEMO)
    for key in ("DATABASE_URL", "MCP_DATABASE_URL", "LOGISTICS_DATABASE_URL"):
        assert make_url(got[key]) == make_url(urls[key]).set(database=DEMO), key
    assert got["VALKEY_URL"].endswith("/2") and PASSWORD in got["VALKEY_URL"]
    assert got["VALKEY_URL"].rsplit("/", 1)[0] == urls["VALKEY_URL"].rsplit("/", 1)[0]
    for key, value in environ.items():
        assert got[key] == value
    assert "CHECKPOINT_DATABASE_URL" not in got, "only the URLs that exist are set"
    tmpl = m.child_environment(environ, urls, TEMPLATE)
    assert make_url(tmpl["DATABASE_URL"]).database == TEMPLATE
    assert tmpl["VALKEY_URL"].endswith("/1"), "the template build does not move Valkey"
    with pytest.raises(ValueError):
        m.child_environment(environ, urls, "harborline")


# --- 3. the fingerprint --------------------------------------------------------------------------------
def build_root(tmp_path: Path) -> tuple[Path, Path]:
    root = tmp_path / "root"
    files = {
        "migrations/versions/0001_a.py": "rev = 'a'\n",
        "services/commerce-mcp/migrations/versions/m0001.py": "rev = 'm'\n",
        "services/logistics-mock/migrations/versions/l0001.py": "rev = 'l'\n",
        "kb/returns.md": "# Returns\nthirty days\n",
        "kb/care.md": "# Care\nwash cold\n",
        "packages/rag/src/rag/ingest.py": "VERSION = 1\n",
        "scripts/demo_db.py": "# the script itself\n",
    }
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    cases = root / "evals" / "demo"
    cases.mkdir(parents=True)
    (cases / "cases.json").write_bytes((REPO / "evals" / "demo" / "cases.json").read_bytes())
    seed = write_demo_seed(tmp_path / "seed")
    with (seed / "orders.jsonl").open("a", encoding="utf-8") as fh:
        fh.write('\n{"ref": "SO-UNUSED", "so_no": "SO-UNUSED", "buyer_ref": "B-0"}\n')
    with (seed / "order_lines.jsonl").open("a", encoding="utf-8") as fh:
        fh.write('\n{"ref": "SO-UNUSED-L001", "order_ref": "SO-UNUSED", "qty": 1}\n')
    add_logistics(seed)
    return root, seed


DEMO_BUYERS = ("B-12931", "B-17873", "B-16923", "B-16353")


def jl(path: Path, rows: list[dict[str, Any]], *, append: bool = False) -> None:
    import json

    with path.open("a" if append else "w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row) + "\n")


def add_logistics(seed: Path) -> None:
    """Orders of the four demo buyers (one of them is no demo case's order: SO-EXTRA), and of
    another buyer, each with a shipment, a container and ACT/PLN events."""
    orders = [
        {"ref": "SO-EXTRA", "so_no": "SO-EXTRA", "buyer_ref": "B-17873"},
        {"ref": "SO-EXTRA2", "so_no": "SO-EXTRA2", "buyer_ref": "B-16353"},
        {"ref": "SO-FOREIGN", "so_no": "SO-FOREIGN", "buyer_ref": "B-99999"},
    ]
    jl(seed / "orders.jsonl", orders, append=True)
    shipments, equipment, events = [], [], []
    refs = ["SO-2026-14903", "SO-2026-15047", "SO-EXTRA", "SO-EXTRA2", "SO-FOREIGN"]
    for order in refs:
        ship = f"SHP-{order}"
        shipments.append({"ref": ship, "order_ref": order, "pol": "CNNGB", "pod": "GBFXT"})
        equipment.append({"ref": f"{ship}-C1", "shipment_ref": ship})
        for n, (cls, code, day) in enumerate(
            [("PLN", "DEPA", 1), ("ACT", "DEPA", 2), ("ACT", "ARRI", 20)], start=1
        ):
            events.append(
                {
                    "ref": f"{ship}-E{n}", "shipment_ref": ship, "equipment_ref": f"{ship}-C1",
                    "event_type": "TRANSPORT", "classifier": cls, "code": code,
                    "event_datetime": f"2026-11-{day:02d}T10:00:00Z", "location": "GBFXT" if code == "ARRI" else "CNNGB",
                    "empty_indicator": None,
                }
            )  # fmt: skip
    jl(seed / "shipments.jsonl", shipments)
    jl(seed / "equipment.jsonl", equipment)
    jl(seed / "events.jsonl", events)


def refs_of(rows: list[dict[str, Any]]) -> set[str]:
    return {str(r["ref"]) for r in rows}


# --- 3c. the logistics rows of the template: every order of the four demo buyers ------------
def test_the_demo_buyers_and_the_sim_clock_are_constants() -> None:
    m = demo_db()
    assert tuple(m.DEMO_BUYERS) == DEMO_BUYERS
    assert m.SIM_CLOCK == "2026-12-09T00:00:00Z"


def test_every_order_of_the_demo_buyers_is_loaded_and_no_other_buyers(tmp_path: Path) -> None:
    m = demo_db()
    _root, seed = build_root(tmp_path)
    rows = m.logistics_rows(seed, DEMO_BUYERS)
    assert set(rows) == {"shipments", "equipment", "events"}
    assert refs_of(rows["shipments"]) == {
        "SHP-SO-2026-14903", "SHP-SO-2026-15047", "SHP-SO-EXTRA", "SHP-SO-EXTRA2",
    }  # fmt: skip
    assert "SHP-SO-FOREIGN" not in refs_of(rows["shipments"])
    assert refs_of(rows["equipment"]) == {f"{s}-C1" for s in refs_of(rows["shipments"])}
    assert {r["shipment_ref"] for r in rows["events"]} == refs_of(rows["shipments"])
    assert len(rows["events"]) == 4 * 3, "every event of a kept shipment, no event of another"


def test_the_filter_is_by_buyer_not_by_the_four_case_orders(tmp_path: Path) -> None:
    """An order's status in list_orders comes from its logistics events, so the orders of the
    demo buyers that no case posts about are loaded too."""
    m = demo_db()
    _root, seed = build_root(tmp_path)
    only_one = m.logistics_rows(seed, ("B-17873",))
    assert refs_of(only_one["shipments"]) == {"SHP-SO-2026-14903", "SHP-SO-EXTRA"}
    assert m.logistics_rows(seed, ())["shipments"] == []


def test_statuses_derived_from_the_filtered_rows_equal_those_of_the_whole_build(
    tmp_path: Path,
) -> None:
    import json
    from datetime import datetime

    from erp_gateway.status import ErpOrderState, Milestone, derive_order_status

    m = demo_db()
    _root, seed = build_root(tmp_path)
    clock = datetime.fromisoformat(m.SIM_CLOCK.replace("Z", "+00:00"))
    whole = [json.loads(x) for x in (seed / "events.jsonl").read_text("utf-8").splitlines() if x]
    shipments = [
        json.loads(x) for x in (seed / "shipments.jsonl").read_text("utf-8").splitlines() if x
    ]
    rows = m.logistics_rows(seed, DEMO_BUYERS)

    def status(events: list[dict[str, Any]], shipment: dict[str, Any]) -> str:
        known = [
            Milestone(
                event_type=e["event_type"], classifier=e["classifier"], code=e["code"],
                location=e["location"], empty_indicator=e["empty_indicator"],
                event_datetime=e["event_datetime"], created_at=e["event_datetime"],
            )
            for e in events
            if e["shipment_ref"] == shipment["ref"]
            and datetime.fromisoformat(e["event_datetime"].replace("Z", "+00:00")) <= clock
        ]  # fmt: skip
        erp = ErpOrderState(
            state="sale", deposit_required=False, deposit_paid=False, picking_state="assigned"
        )
        return derive_order_status(erp, known, pol=shipment["pol"], pod=shipment["pod"])

    assert rows["shipments"], "the filtered build has shipments"
    for shipment in rows["shipments"]:
        original = next(x for x in shipments if x["ref"] == shipment["ref"])
        assert status(rows["events"], shipment) == status(whole, original)
        assert status(rows["events"], shipment) == "ARRIVED"
    assert len({e["ref"] for e in rows["events"]}) == len(rows["events"])


def test_the_fingerprint_covers_the_logistics_rows_of_the_demo_buyers(tmp_path: Path) -> None:
    import json

    m = demo_db()
    root, seed = build_root(tmp_path)
    before = m.fingerprint(root, seed)

    def edit(ship: str) -> None:
        path = seed / "events.jsonl"
        rows = [json.loads(x) for x in path.read_text("utf-8").splitlines() if x]
        for row in rows:
            if row["shipment_ref"] == ship and row["code"] == "ARRI":
                row["event_datetime"] = "2026-12-30T10:00:00Z"
        jl(path, rows)

    edit("SHP-SO-FOREIGN")
    assert m.fingerprint(root, seed) == before, "another buyer's events are not an input"
    edit("SHP-SO-EXTRA")
    assert m.fingerprint(root, seed) != before, "an order no case posts about, a demo buyer's"


def test_the_same_inputs_give_the_same_fingerprint(tmp_path: Path) -> None:
    m = demo_db()
    root, seed = build_root(tmp_path)
    a = m.fingerprint(root, seed)
    assert isinstance(a, str) and a and "'" not in a and len(a) <= 200
    assert m.fingerprint(root, seed) == a


@pytest.mark.parametrize(
    "rel",
    [
        "migrations/versions/0001_a.py",
        "services/commerce-mcp/migrations/versions/m0001.py",
        "services/logistics-mock/migrations/versions/l0001.py",
        "kb/returns.md",
        "packages/rag/src/rag/ingest.py",
        "evals/demo/cases.json",
        "scripts/demo_db.py",
    ],
)
def test_a_changed_input_file_changes_the_fingerprint(tmp_path: Path, rel: str) -> None:
    m = demo_db()
    root, seed = build_root(tmp_path)
    before = m.fingerprint(root, seed)
    path = root / rel
    path.write_bytes(path.read_bytes() + b"\n ")
    assert m.fingerprint(root, seed) != before


@pytest.mark.parametrize("rel", ["kb/new.md", "migrations/versions/0002_b.py"])
def test_a_new_file_changes_the_fingerprint(tmp_path: Path, rel: str) -> None:
    m = demo_db()
    root, seed = build_root(tmp_path)
    before = m.fingerprint(root, seed)
    (root / rel).write_text("x\n", encoding="utf-8")
    assert m.fingerprint(root, seed) != before


def test_a_deleted_kb_file_changes_the_fingerprint(tmp_path: Path) -> None:
    m = demo_db()
    root, seed = build_root(tmp_path)
    before = m.fingerprint(root, seed)
    (root / "kb" / "care.md").unlink()
    assert m.fingerprint(root, seed) != before


def test_only_the_seed_rows_the_demo_uses_count(tmp_path: Path) -> None:
    import json

    m = demo_db()
    root, seed = build_root(tmp_path)
    before = m.fingerprint(root, seed)

    def rewrite(name: str, ref_key: str, ref: str, **change: Any) -> None:
        path = seed / f"{name}.jsonl"
        rows = [json.loads(x) for x in path.read_text("utf-8").splitlines() if x.strip()]
        for row in rows:
            if row[ref_key] == ref:
                row.update(change)
        path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")

    rewrite("orders", "ref", "SO-UNUSED", po_no="changed")
    rewrite("order_lines", "order_ref", "SO-UNUSED", qty=99)
    assert m.fingerprint(root, seed) == before, "an order no demo case uses is not an input"
    rewrite("orders", "ref", "SO-2026-14903", po_no="changed")
    changed_order = m.fingerprint(root, seed)
    assert changed_order != before
    rewrite("order_lines", "order_ref", "SO-2026-14903", qty=99)
    assert m.fingerprint(root, seed) != changed_order


# --- 3b. the template is built when missing or stale, comment written LAST ----------------------
def test_an_unchanged_fingerprint_does_not_rebuild() -> None:
    m = demo_db()
    ex = FakeExecutor(comment="fp-1")
    built: list[int] = []
    assert m.ensure_template(ex, lambda: built.append(1), "fp-1") is False
    assert built == []
    assert all(not normal(sql).startswith(("drop", "create", "comment")) for _d, sql in ex.calls)


def test_a_stale_template_is_rebuilt_in_order_with_the_comment_last() -> None:
    m = demo_db()
    ex = FakeExecutor(comment="fp-OLD")
    marks: list[int] = []
    assert m.ensure_template(ex, lambda: marks.append(len(ex.calls)), "fp-2") is True
    stmts = ex.statements()
    drop = next(i for i, s in enumerate(stmts) if s.startswith("drop database"))
    create = next(i for i, s in enumerate(stmts) if s.startswith("create database"))
    comment = next(i for i, s in enumerate(stmts) if s.startswith("comment on database"))
    assert drop < create < marks[0] <= comment
    assert comment == len(stmts) - 1, "the fingerprint comment is the LAST statement"
    assert TEMPLATE in stmts[drop] and TEMPLATE in stmts[create] and "fp-2" in stmts[comment]
    assert all(db == "postgres" for db, s in ex.calls if s.lower().lstrip().startswith(("drop", "create")))  # fmt: skip
    assert ex.comment == "fp-2"


def test_a_template_without_a_comment_counts_as_missing_and_is_built() -> None:
    m = demo_db()
    ex = FakeExecutor(comment=None)
    built: list[int] = []
    assert m.ensure_template(ex, lambda: built.append(1), "fp-1") is True
    assert built == [1]


def test_a_failed_build_leaves_no_comment_so_the_next_run_rebuilds() -> None:
    m = demo_db()
    ex = FakeExecutor(comment="fp-OLD")

    def boom() -> None:
        raise RuntimeError("alembic failed")

    with pytest.raises(RuntimeError):
        m.ensure_template(ex, boom, "fp-2")
    assert not any(s.startswith("comment on database") for s in ex.statements())
    assert ex.comment is None, "the half-built template has no fingerprint"
    built: list[int] = []
    assert m.ensure_template(ex, lambda: built.append(1), "fp-2") is True
    assert built == [1]


# --- 4. reset: drop, create from the template, per-database role settings and grants ------------
def test_reset_drops_creates_from_the_template_then_applies_settings_and_grants() -> None:
    m = demo_db()
    ex = FakeExecutor()
    m.reset(ex)
    stmts = ex.statements()
    assert all(s.count(";") <= 1 for s in stmts), "one statement per call"
    assert stmts[0].startswith("drop database") and DEMO in stmts[0] and TEMPLATE not in stmts[0]
    assert stmts[1].startswith("create database") and DEMO in stmts[1]
    assert re.search(rf"template {TEMPLATE}\b", stmts[1])
    assert ex.calls[0][0] == "postgres" and ex.calls[1][0] == "postgres"
    rest = stmts[2:]
    for role, schema in bootstrap_role_settings():
        want = f"alter role {role} in database {DEMO} set search_path = {schema}"
        assert any(s.startswith(want) for s in rest), want
    for role in bootstrap_connect_roles():
        assert any(re.match(rf"grant connect on database {DEMO} to {role}\b", s) for s in rest), (
            role
        )
    for s in rest:
        assert s.startswith(("alter role", "grant connect")), f"unexpected after create: {s}"


def test_reset_never_names_the_dev_database() -> None:
    m = demo_db()
    ex = FakeExecutor()
    m.reset(ex)
    for s in ex.statements():
        assert not re.search(r"(?<![\w])harborline(?![\w])", s), s
        assert " odoo" not in s and "langfuse" not in s


def test_bootstrap_still_lists_the_roles_the_reset_must_grant() -> None:
    roles = bootstrap_connect_roles()
    assert {"mcp", "mcp_app", "app_worker", "app_api", "logistics"} <= set(roles)
    assert {r for r, _s in bootstrap_role_settings()} >= {"logistics", "mcp", "mcp_app"}


def test_no_role_gets_createdb_and_the_script_has_no_password() -> None:
    boot = BOOTSTRAP.read_text(encoding="utf-8")
    code = "\n".join(x for x in boot.splitlines() if not x.lstrip().startswith("--"))
    assert code.count("CREATEDB") == 1, "comments aside, one statement grants CREATEDB"
    assert "ALTER ROLE odoo WITH LOGIN CREATEDB" in code
    source = SCRIPT.read_text(encoding="utf-8") if SCRIPT.exists() else ""
    assert source, "scripts/demo_db.py does not exist"
    assert "createdb" not in source.lower().replace("create database", "")
    assert not re.search(r"password\s*=\s*['\"]\w", source, re.I)
    assert "docker" in source and "exec" in source and "-T" in source and "psql" in source
    assert "users.py" in source, "the template holds the demo supervisor (users.py create)"


def test_the_script_never_prints_a_connection_string() -> None:
    source = SCRIPT.read_text(encoding="utf-8") if SCRIPT.exists() else ""
    assert source, "scripts/demo_db.py does not exist"
    for n, line in enumerate(source.splitlines(), start=1):
        if re.search(r"\bprint\(|logger\.|log\.|echo\b|sys\.std(err|out)\.write", line):
            assert not re.search(r"url|password|dsn|secret|environ|env\b", line, re.I), (
                f"demo_db.py:{n} prints near a credential: {line.strip()}"
            )


def test_main_has_the_three_subcommands() -> None:
    m = demo_db()
    assert callable(m.main)
    with pytest.raises(SystemExit) as caught:
        m.main(["--help"])
    assert caught.value.code == 0
    source = SCRIPT.read_text(encoding="utf-8")
    for sub in ("template", "reset", "run"):
        assert re.search(rf"['\"]{sub}['\"]", source), sub


def test_run_subcommand_runs_a_command_on_the_demo_database_env(tmp_path: Path) -> None:
    """`demo_db.py run -- CMD...` is how make demo's token and driver reach the demo database."""
    result = subprocess.run(  # noqa: S603
        [sys.executable, str(SCRIPT), "run", "--help"],
        capture_output=True, text=True, timeout=60, check=False, cwd=tmp_path,
    )  # fmt: skip
    assert result.returncode == 0, result.stderr[-300:]
    assert "--" in result.stdout or "command" in result.stdout.lower()
