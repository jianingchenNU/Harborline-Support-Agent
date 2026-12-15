"""M1.8: pure parts of the Odoo seeding orchestrator (data/seed_odoo.py). No Docker."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import seed_odoo as seed_odoo_module
from seed_odoo import (
    SeedError,
    SeedRunner,
    build_manifest,
    parse_shell_output,
    seed_odoo,
    write_manifest,
)
from test_sanity import _invoice, _line, _note, _order, _payment, good_build, write

COMPOSE = ["docker", "compose", "-f", "c.yml"]


class FakeRun:
    def __init__(self, stdout: str = "") -> None:
        self.calls: list[tuple[list[str], dict[str, Any]]] = []
        self.stdout = stdout

    def __call__(self, argv: list[str], **kwargs: Any) -> Any:
        self.calls.append((list(argv), kwargs))

        class Done:
            returncode = 0

        done = Done()
        done.stdout = self.stdout  # type: ignore[attr-defined]
        return done


# --------------------------------------------------------------------------- parse_shell_output


def test_parse_shell_output_reads_both_lines_and_ignores_the_rest() -> None:
    text = (
        "noise\n[seed buyers] 3\n"
        'HL_SEED_RESULT={"orders": 2, "invoices": 5}\n'
        "more noise {not json}\n"
        'HL_SEED_TOTALS={"orders": 10, "invoices": 20}\n'
    )
    created, totals = parse_shell_output(text)
    assert created == {"orders": 2, "invoices": 5}
    assert totals == {"orders": 10, "invoices": 20}


@pytest.mark.parametrize(
    "text",
    ["", "nothing here", 'HL_SEED_RESULT={"a": 1}\n', 'HL_SEED_TOTALS={"a": 1}\n'],
)
def test_missing_line_raises_seed_error_without_echoing_output(text: str) -> None:
    secret = "SECRET-CUSTOMER-DATA"
    with pytest.raises(SeedError) as exc:
        parse_shell_output(text + f"\n{secret}\n")
    assert isinstance(exc.value, RuntimeError)
    assert "seed shell did not report" in str(exc.value)
    assert secret not in str(exc.value)


# --------------------------------------------------------------------------- manifest

BUILD = {
    "seed": 42,
    "counts": {"orders": 3},
    "sha256": {"orders.jsonl": "abc"},
    "generated_at": "2026-12-09T00:00:00Z",
    "odoo_ids": [1, 2],
}


def test_build_manifest_copies_only_the_stable_keys() -> None:
    m = build_manifest(BUILD, {"orders": 3}, {"shipments": 1})
    assert m == {
        "source": {"seed": 42, "counts": {"orders": 3}, "sha256": {"orders.jsonl": "abc"}},
        "odoo": {"orders": 3},
        "logistics": {"shipments": 1},
    }
    assert "generated_at" not in json.dumps(m)
    assert "odoo_ids" not in json.dumps(m)


def test_write_manifest_is_sorted_indented_newline_terminated_and_stable(tmp_path: Path) -> None:
    m = build_manifest(BUILD, {"b": 2, "a": 1}, {})
    p1, p2 = tmp_path / "1.json", tmp_path / "2.json"
    write_manifest(p1, m)
    write_manifest(p2, json.loads(json.dumps(m)))
    raw = p1.read_bytes()
    assert raw == p2.read_bytes()
    assert raw.endswith(b"\n")
    assert not raw.endswith(b"\n\n")
    text = raw.decode()
    assert json.loads(text) == m
    assert text == json.dumps(m, sort_keys=True, indent=2) + "\n"
    assert text.index('"a": 1') < text.index('"b": 2')


# --------------------------------------------------------------------------- SeedRunner


def test_copy_in_builds_a_compose_cp_argv(tmp_path: Path) -> None:
    run = FakeRun()
    SeedRunner(COMPOSE, run=run).copy_in("odoo", tmp_path / "build", "/tmp/hl")  # noqa: S108
    [(argv, kwargs)] = run.calls
    assert argv == [*COMPOSE, "cp", str(tmp_path / "build"), "odoo:/tmp/hl"]
    assert kwargs["check"] is True
    assert not kwargs.get("shell")


def test_odoo_shell_passes_the_script_on_stdin_and_sorted_env(tmp_path: Path) -> None:
    script = tmp_path / "s.py"
    script.write_text("print('hi')\n", encoding="utf-8")
    run = FakeRun(stdout="HL_SEED_RESULT={}\n")
    out = SeedRunner(COMPOSE, run=run).odoo_shell(script, {"B": "2", "A": "1"})
    assert out == "HL_SEED_RESULT={}\n"
    [(argv, kwargs)] = run.calls
    assert argv[: len(COMPOSE) + 2] == [*COMPOSE, "exec", "-T"]
    assert argv[len(COMPOSE) + 2 : len(COMPOSE) + 6] == ["-e", "A=1", "-e", "B=2"]
    assert argv[len(COMPOSE) + 6 :][:3] == ["odoo", "odoo", "shell"]
    tail = argv[len(COMPOSE) + 6 :]
    assert tail[tail.index("-c") + 1] == "/tmp/odoo.conf"  # noqa: S108
    assert "-d" in tail
    assert "--no-http" in tail
    assert kwargs["input"] == "print('hi')\n"
    assert kwargs["capture_output"] is True
    assert kwargs["text"] is True
    assert kwargs["check"] is True
    assert not kwargs.get("shell")


def test_every_call_uses_an_argv_list_never_a_shell_string(tmp_path: Path) -> None:
    script = tmp_path / "s.py"
    script.write_text("", encoding="utf-8")
    run = FakeRun()
    runner = SeedRunner(COMPOSE, run=run)
    runner.copy_in("odoo", tmp_path, "/x")
    runner.odoo_shell(script, {})
    assert all(isinstance(argv, list) for argv, _ in run.calls)
    assert all(not kw.get("shell") for _, kw in run.calls)


# --------------------------------------------------------------------------- sanity gate


def polluted_build(tmp_path: Path) -> Path:
    """Two notes of 465120 on a fully paid 465120 order (the real defect)."""
    inv = _invoice()
    return write(
        tmp_path / "polluted",
        orders=[_order()],
        order_lines=[_line(qty=4651, price=100), _line(n=2, qty=1, price=20)],
        invoices=[inv],
        payments=[_payment(inv.ref, 465_120)],
        credit_notes=[_note(1, 465_120), _note(2, 465_120)],
    )


def test_seed_odoo_refuses_a_polluted_build_before_any_docker_call(tmp_path: Path) -> None:
    run = FakeRun()
    runner = SeedRunner(COMPOSE, run=run)
    with pytest.raises(SeedError) as exc:
        seed_odoo(runner, polluted_build(tmp_path), None, "build")
    assert "SO-2026-10001 credited 930240 > paid 465120" in str(exc.value)
    assert run.calls == []


def test_seed_odoo_accepts_a_clean_build(tmp_path: Path) -> None:
    run = FakeRun(stdout='HL_SEED_RESULT={"orders": 1}\nHL_SEED_TOTALS={"orders": 1}\n')
    totals = seed_odoo(SeedRunner(COMPOSE, run=run), good_build(tmp_path), None, "build")
    assert totals == {"orders": 1}
    assert run.calls  # it went on to talk to the container


def test_main_refuses_a_polluted_build_before_any_docker_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    run = FakeRun()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        seed_odoo_module, "SeedRunner", lambda compose, db="odoo": SeedRunner(compose, run=run)
    )
    code = seed_odoo_module.main(["--build", str(polluted_build(tmp_path)), "--logistics"])
    err = capsys.readouterr().err
    assert code == 1
    assert err.strip().splitlines()[-1].startswith("seed: error:")
    assert "credited" in err
    assert run.calls == []
