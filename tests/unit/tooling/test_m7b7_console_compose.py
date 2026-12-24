"""M7.B7: the console in compose and the `demo-ui` target. Static: nothing is started."""

from __future__ import annotations

import os
import re
import signal
import subprocess
import sys
import textwrap
from pathlib import Path

from fakes.compose_env import SERVICES, env_of, substitute
from fakes.m64_env import REPO, expand, makefile_recipes

CONSOLE = SERVICES["console"]


def test_the_console_is_built_from_its_dockerfile_for_the_api_of_the_stack() -> None:
    assert CONSOLE["build"] == {
        "context": "..",
        "dockerfile": "apps/console/Dockerfile",
        "args": {"CONSOLE_API_ORIGIN": "http://api:8000"},
    }
    assert CONSOLE["depends_on"] == {"api": {"condition": "service_healthy"}}
    assert "profiles" not in CONSOLE, "make up starts it"


def test_the_console_holds_no_setting_no_secret_and_no_volume() -> None:
    assert not {"environment", "env_file", "volumes", "secrets", "configs"} & set(CONSOLE)


def test_the_console_container_is_locked_down() -> None:
    assert CONSOLE["read_only"] is True
    assert CONSOLE["cap_drop"] == ["ALL"]
    assert CONSOLE["security_opt"] == ["no-new-privileges:true"]
    assert CONSOLE["tmpfs"] == ["/tmp", "/srv/console/.next/cache"]  # noqa: S108
    assert not {"privileged", "cap_add", "network_mode"} & set(CONSOLE)


def test_the_port_is_local_and_the_apis_origin_follows_it() -> None:
    (port,) = CONSOLE["ports"]
    for host, number in (({}, "3000"), ({"CONSOLE_PORT": "3456"}, "3456")):
        assert substitute(port, host) == f"127.0.0.1:{number}:3000"
        assert env_of("api", host)["CONSOLE_ORIGIN"] == f"http://localhost:{number}"


def test_only_the_api_gets_the_origin() -> None:
    assert [s for s in SERVICES if "CONSOLE_ORIGIN" in env_of(s)] == ["api"]


def test_demo_ui_runs_the_lines_of_demo_and_then_the_driver_with_the_console() -> None:
    recipes = makefile_recipes()
    deps, own = recipes["demo-ui"]
    assert deps == ["demo"], "the database steps are shared, not copied"
    lines = expand("demo-ui", recipes)
    assert lines[: -len(own)] == expand("demo", recipes)
    text = "\n".join(own)
    assert "evals.demo.driver --console" in text
    assert "scripts/demo_db.py run --" in text
    assert "MODEL_MODE=replay" in text
    assert "http://localhost:" in text
    for forbidden in ("127.0.0.1", "issue-token", "cat ", "--record", " rm ", "down"):
        assert forbidden not in text, forbidden


def test_demo_does_not_start_the_console_and_demo_ui_leaves_the_scripted_run_out() -> None:
    makefile = (REPO / "Makefile").read_text(encoding="utf-8")
    assert "\nDEMO_UI :=\n" in makefile, "a value from the environment does not count"
    assert "\ndemo-ui: DEMO_UI := 1\n" in makefile
    body = makefile_recipes()["demo"][1]
    stack = [x for x in body if "--build" in x]
    assert len(stack) == 1
    assert stack[0].endswith("$(if $(DEMO_UI),,--scale console=0)")
    (scripted,) = [x for x in body if "issue-token" in x]
    assert scripted.startswith("@$(if $(DEMO_UI),exit 0; )")


def test_ctrl_c_is_answered_by_the_command_and_not_by_demo_db(tmp_path: Path) -> None:
    """`demo_db.py run` waits for its command on Ctrl+C and passes on its exit code."""
    ready = tmp_path / "ready"
    command = textwrap.dedent(f"""
        import pathlib, sys, time
        try:
            pathlib.Path({str(ready)!r}).touch()
            time.sleep(30)
        except KeyboardInterrupt:
            time.sleep(1)
            print("stopped cleanly")
            sys.exit(130)
    """)
    script = textwrap.dedent(f"""
        import sys
        from scripts import demo_db
        demo_db.host_urls = lambda: {{}}
        demo_db.verify_databases = lambda *_: None
        sys.exit(demo_db._run(["--", sys.executable, "-c", {command!r}]))
    """)
    with subprocess.Popen(  # noqa: S603
        [sys.executable, "-c", script],
        cwd=REPO, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        start_new_session=True,
    ) as process:  # fmt: skip
        try:
            for _ in range(200):
                if ready.exists():
                    break
                try:
                    process.wait(0.1)
                except subprocess.TimeoutExpired:
                    continue
            assert ready.exists(), "the command did not start"
            os.killpg(process.pid, signal.SIGINT)
            out, _ = process.communicate(timeout=20)
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
    assert process.returncode == 130
    assert out == "stopped cleanly\n", "no traceback of either process"


def test_the_guide_names_the_commands_and_the_screenshots() -> None:
    guide = (REPO / "docs" / "demo.md").read_text(encoding="utf-8")
    for command in ("make demo", "make demo-ui", "make up"):
        assert f"`{command}`" in guide
    assert sorted(re.findall(r"\(img/([\w-]+)\.png\)", guide)) == [
        "01-ticket-queue", "02-approval-evidence", "03-two-keys", "04-held-reply", "05-audit-trail",
        "06-photo", "07-reply-editor", "08-own-reply", "09-mine",
    ]  # fmt: skip
    assert "(docs/demo.md)" in (REPO / "README.md").read_text(encoding="utf-8")
