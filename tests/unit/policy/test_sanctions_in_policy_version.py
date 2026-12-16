"""M2.3 review fix 3: the sanctions list is part of order_change's policy_version, so an audit
row names exactly the list that screened the destination. Changing sanctions.yaml changes
order_change's policy_version and no other policy's.

Assumption (public API the implementer must provide): `PolicyRegistry.from_dir(dir, exclude=...)`
and `load_policy(dir/order_change.yaml)` read the sanctions list from `dir/sanctions.yaml`
(the file next to the policy), not only from the shipped module constant."""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest

from policy.registry import NON_POLICY_FILES, POLICIES_DIR, PolicyRegistry, default_registry

VERSION = re.compile(r"\d{4}\.\d+\.\d+\+[0-9a-f]{12}")


def _copy(tmp_path: Path, name: str) -> Path:
    dest = tmp_path / name
    shutil.copytree(POLICIES_DIR, dest)
    return dest


def _versions(directory: Path) -> dict[str, str]:
    registry = PolicyRegistry.from_dir(directory, exclude=NON_POLICY_FILES)
    return {pid: registry.get(pid).policy_version for pid in sorted(registry.ids())}


def test_an_unchanged_copy_has_the_shipped_versions(tmp_path: Path) -> None:
    shipped = default_registry()
    expected = {pid: shipped.get(pid).policy_version for pid in sorted(shipped.ids())}
    assert _versions(_copy(tmp_path, "same")) == expected
    assert all(VERSION.fullmatch(v) for v in expected.values())


def test_editing_the_sanctions_list_changes_only_order_change(tmp_path: Path) -> None:
    before = _versions(_copy(tmp_path, "a"))
    edited = _copy(tmp_path, "b")
    sanctions = edited / "sanctions.yaml"
    sanctions.write_text(
        sanctions.read_text(encoding="utf-8") + "  - Otherland\n", encoding="utf-8"
    )
    after = _versions(edited)
    assert after["order_change"] != before["order_change"]
    assert VERSION.fullmatch(after["order_change"])
    for pid in before.keys() - {"order_change"}:
        assert after[pid] == before[pid], pid


def test_a_whitespace_only_sanctions_edit_is_still_a_new_version(tmp_path: Path) -> None:
    """The hash covers the file bytes, like the policy files themselves."""
    before = _versions(_copy(tmp_path, "a"))
    edited = _copy(tmp_path, "b")
    sanctions = edited / "sanctions.yaml"
    sanctions.write_text(sanctions.read_text(encoding="utf-8") + "\n# reviewed\n", encoding="utf-8")
    assert _versions(edited)["order_change"] != before["order_change"]


def test_editing_a_policy_file_still_changes_its_own_version(tmp_path: Path) -> None:
    before = _versions(_copy(tmp_path, "a"))
    edited = _copy(tmp_path, "b")
    path = edited / "claims_refunds.yaml"
    path.write_text(path.read_text(encoding="utf-8") + "\n# note\n", encoding="utf-8")
    after = _versions(edited)
    assert after["claims_refunds"] != before["claims_refunds"]
    assert after["order_change"] == before["order_change"]
    assert after["cancellation"] == before["cancellation"]


@pytest.mark.parametrize("policy_id", ["claims_refunds", "cancellation"])
def test_other_policies_do_not_depend_on_the_sanctions_file(tmp_path: Path, policy_id: str) -> None:
    without = _copy(tmp_path, "w")
    (without / "sanctions.yaml").write_text(
        'version: "x"\ndestinations:\n  - Elsewhere\n', encoding="utf-8"
    )
    assert _versions(without)[policy_id] == default_registry().get(policy_id).policy_version
