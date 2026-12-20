"""CI builds every service image (owner ruling 2026-12-20, decision 41): "CI builds the
commerce-mcp image (decision 41), so a broken Dockerfile fails the PR."

Static parse of `.github/workflows/ci.yml`: the `build` job's matrix must hold one entry per
Dockerfile under `apps/` and `services/`, each built from the repository root as the context
and never pushed.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import pytest
import yaml

REPO = Path(__file__).resolve().parents[3]
CI: dict[str, Any] = yaml.safe_load((REPO / ".github" / "workflows" / "ci.yml").read_text())


def dockerfiles() -> list[str]:
    found = [*REPO.glob("apps/*/Dockerfile"), *REPO.glob("services/*/Dockerfile")]
    return sorted(p.relative_to(REPO).as_posix() for p in found)


def matrix_entries() -> list[dict[str, str]]:
    return CI["jobs"]["build"]["strategy"]["matrix"]["include"]


def test_there_are_service_dockerfiles_to_build() -> None:
    assert "services/commerce-mcp/Dockerfile" in dockerfiles()


def test_the_build_matrix_holds_every_dockerfile_of_apps_and_services() -> None:
    assert sorted(e["dockerfile"] for e in matrix_entries()) == dockerfiles()


def test_commerce_mcp_is_built_by_ci() -> None:
    entries = {e["app"]: e["dockerfile"] for e in matrix_entries()}
    assert entries.get("commerce-mcp") == "services/commerce-mcp/Dockerfile"


@pytest.mark.parametrize("dockerfile", dockerfiles())
def test_each_matrix_entry_is_named_after_its_directory(dockerfile: str) -> None:
    (entry,) = [e for e in matrix_entries() if e["dockerfile"] == dockerfile]
    assert entry["app"] == dockerfile.split("/")[1]


def test_the_matrix_has_no_duplicate_image_names() -> None:
    names = [e["app"] for e in matrix_entries()]
    assert len(names) == len(set(names))


def test_the_build_step_builds_the_matrix_dockerfile_from_the_repo_root_without_pushing() -> None:
    steps = CI["jobs"]["build"]["steps"]
    (build,) = [s for s in steps if str(s.get("uses", "")).startswith("docker/build-push-action@")]
    assert build["with"]["file"] == "${{ matrix.dockerfile }}"
    assert build["with"]["context"] == "."
    assert build["with"]["push"] is False


def test_the_build_job_runs_on_pull_requests() -> None:
    keys = cast(dict[object, Any], CI)
    on = keys.get("on", keys.get(True))  # YAML 1.1 reads the bare key `on` as True
    assert isinstance(on, dict)
    assert "pull_request" in cast(dict[object, Any], on)
    assert "if" not in CI["jobs"]["build"]  # not skipped for any event


def test_every_job_that_runs_pytest_checks_out_the_full_history() -> None:
    """The results-file tests resolve the commits of the recordings (`git rev-parse`); a shallow
    checkout (the default, depth 1) does not hold them (PR #6: "4564220 is not a commit")."""
    pytest_jobs = {
        name: job
        for name, job in CI["jobs"].items()
        if any(
            "make test" in str(s.get("run", "")) or "pytest" in str(s.get("run", ""))
            for s in job["steps"]
        )
    }
    assert "test" in pytest_jobs
    for name, job in pytest_jobs.items():
        checkouts = [
            s for s in job["steps"] if str(s.get("uses", "")).startswith("actions/checkout@")
        ]
        assert len(checkouts) == 1, name
        assert checkouts[0].get("with", {}).get("fetch-depth") == 0, name
