"""data/snapshot_guard.py: refuse to snapshot an Odoo DB that is not in the fresh-seed state."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st
from snapshot_guard import (  # pyright: ignore[reportMissingImports]
    TABLES,
    GuardError,
    check,
    clear,
    current_fingerprint,
    fingerprint,
    main,
    mark,
)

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
EXPECTED_TABLES = (
    "sale_order",
    "sale_order_line",
    "account_move",
    "account_payment",
    "stock_picking",
    "stock_move",
    "res_partner",
    "ir_attachment",
    "harborline_claim",
    "harborline_trade_document",
)

value = st.one_of(st.integers(-5, 10**6), st.text(max_size=8))
rows_st = st.lists(st.lists(value, min_size=1, max_size=4), min_size=1, max_size=6)


class FakeRun:
    def __init__(self, stdout: str = "12|345|2026-12-09 00:00:00\n", rc: int = 0) -> None:
        self.stdout = stdout
        self.rc = rc
        self.calls: list[list[str]] = []

    def __call__(self, argv: list[str], **kwargs: Any) -> Any:
        self.calls.append(list(argv))

        class Done:
            pass

        d = Done()
        d.returncode = self.rc  # type: ignore[attr-defined]
        d.stdout = self.stdout  # type: ignore[attr-defined]
        d.stderr = ""  # type: ignore[attr-defined]
        return d


# ------------------------------------------------------------------ fingerprint


def test_tables_constant() -> None:
    assert tuple(TABLES) == EXPECTED_TABLES


@given(rows_st)
def test_fingerprint_is_stable_hex_sha256(rows: list[list[Any]]) -> None:
    fp = fingerprint(rows)
    assert fp == fingerprint([list(r) for r in rows])
    assert len(fp) == 64
    int(fp, 16)


@given(rows_st, st.data())
def test_fingerprint_changes_when_any_value_changes(rows: list[list[Any]], data: Any) -> None:
    i = data.draw(st.integers(0, len(rows) - 1))
    j = data.draw(st.integers(0, len(rows[i]) - 1))
    new = data.draw(value.filter(lambda v: v != rows[i][j] or type(v) is not type(rows[i][j])))
    if new == rows[i][j] and type(new) is type(rows[i][j]):
        return
    changed = [list(r) for r in rows]
    changed[i][j] = new
    # int 1 vs str "1" are different values; equal-looking renderings are not required to differ
    if str(new) == str(rows[i][j]):
        return
    assert fingerprint(changed) != fingerprint(rows)


@given(rows_st)
def test_fingerprint_changes_with_row_count(rows: list[list[Any]]) -> None:
    assert fingerprint([*rows, rows[-1]]) != fingerprint(rows)
    assert fingerprint(rows[:-1]) != fingerprint(rows)


def test_fingerprint_depends_on_row_order() -> None:
    a, b = [1, "x"], [2, "y"]
    assert fingerprint([a, b]) != fingerprint([b, a])


def test_fingerprint_row_boundaries_matter() -> None:
    assert fingerprint([[1, 2], [3]]) != fingerprint([[1], [2, 3]])


# ------------------------------------------------------------------ marker


def test_mark_check_round_trip_creates_parents(tmp_path: Path) -> None:
    marker = tmp_path / "a" / "b" / "seed.marker"
    mark(marker, "abc")
    assert marker.is_file()
    check(marker, "abc")


def test_check_missing_marker_raises_with_seed_hint(tmp_path: Path) -> None:
    with pytest.raises(GuardError) as exc:
        check(tmp_path / "seed.marker", "abc")
    assert "make seed" in str(exc.value)


def test_check_mismatch_raises_with_seed_hint_and_explanation(tmp_path: Path) -> None:
    marker = tmp_path / "seed.marker"
    mark(marker, "abc")
    with pytest.raises(GuardError) as exc:
        check(marker, "def")
    msg = str(exc.value)
    assert "make seed" in msg
    assert "changed" in msg
    assert "test-odoo" in msg


def test_guard_error_is_a_runtime_error() -> None:
    assert issubclass(GuardError, RuntimeError)


def test_clear_is_idempotent_and_makes_check_fail(tmp_path: Path) -> None:
    marker = tmp_path / "seed.marker"
    clear(marker)  # absent: no error
    mark(marker, "abc")
    clear(marker)
    clear(marker)
    assert not marker.exists()
    with pytest.raises(GuardError):
        check(marker, "abc")


# ------------------------------------------------------------------ current_fingerprint


def test_current_fingerprint_builds_psql_argv_over_all_tables() -> None:
    fake = FakeRun()
    current_fingerprint(run=fake, compose=COMPOSE)
    assert fake.calls, "psql must be invoked"
    for argv in fake.calls:
        assert argv[: len(COMPOSE)] == COMPOSE
        tail = argv[len(COMPOSE) :]
        assert tail[:9] == ["exec", "-T", "postgres", "psql", "-U", "postgres", "-d", "odoo", "-tA"]
        assert tail[9] == "-c"
        assert len(tail) == 11
    sql = " ".join(argv[-1] for argv in fake.calls)
    for table in EXPECTED_TABLES:
        assert table in sql
    assert "count(*)" in sql
    assert "coalesce(max(id),0)" in sql
    assert "coalesce(max(write_date)::text,'')" in sql


def test_current_fingerprint_is_deterministic_and_output_sensitive() -> None:
    a = current_fingerprint(run=FakeRun("1|2|x\n"), compose=COMPOSE)
    assert a == current_fingerprint(run=FakeRun("1|2|x\n"), compose=COMPOSE)
    assert a != current_fingerprint(run=FakeRun("1|3|x\n"), compose=COMPOSE)
    assert len(a) == 64


# ------------------------------------------------------------------ CLI


def test_cli_mark_check_clear_exit_codes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    marker = str(tmp_path / "seed.marker")
    fake = FakeRun("1|2|x\n")
    assert main(["check", "--marker", marker], run=fake) == 1
    assert "make seed" in capsys.readouterr().err
    assert main(["mark", "--marker", marker], run=fake) == 0
    assert main(["check", "--marker", marker], run=fake) == 0
    changed = FakeRun("9|9|y\n")
    assert main(["check", "--marker", marker], run=changed) == 1
    assert "make seed" in capsys.readouterr().err
    assert main(["clear", "--marker", marker], run=fake) == 0
    assert main(["clear", "--marker", marker], run=fake) == 0
    assert main(["check", "--marker", marker], run=fake) == 1


def test_cli_clear_does_not_query_the_database(tmp_path: Path) -> None:
    fake = FakeRun()
    assert main(["clear", "--marker", str(tmp_path / "m")], run=fake) == 0
    assert fake.calls == []


def test_default_marker_path_is_data_snapshots_seed_marker() -> None:
    import snapshot_guard  # pyright: ignore[reportMissingImports]

    assert Path(snapshot_guard.DEFAULT_MARKER).as_posix().endswith("data/snapshots/seed.marker")
