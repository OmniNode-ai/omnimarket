# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The RSD hand-over check over a real git repository with a pushed branch (OMN-28204)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env
from pydantic import JsonValue

from omnimarket.nodes.node_rsd_handover_check_effect import (
    runtime_rsd_handover_check as runtime,
)
from omnimarket.nodes.node_rsd_handover_check_effect.handlers.handler_rsd_handover_check import (
    HandlerRsdHandoverCheck,
)
from omnimarket.nodes.node_rsd_handover_check_effect.models.model_rsd_handover_check import (
    EnumHandoverVerdict,
    ModelRsdHandoverCheckPolicy,
    ModelRsdHandoverCheckResult,
)
from omnimarket.nodes.node_rsd_handover_check_effect.runtime_rsd_handover_check import (
    build_request,
    load_policy,
    resolve_time_limit_s,
)

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[3]
FIXTURE = REPO_ROOT / "tests/fixtures/rsd_handover_check/unbound_delivered_label.yaml"
PYTEST = f"{sys.executable} -m pytest"

# A stand-in for the repository's CI selector: it picks one test for a source change and
# records the arguments it was called with.
SELECTOR = """
import json, sys
open(".git/selector-args", "w").write(" ".join(sys.argv[1:]))
print(json.dumps({"is_full_suite": False, "selected_paths": ["tests/test_selected.py"]}))
"""


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(root), *args],
        check=True,
        capture_output=True,
        env=scrub_git_location_env(os.environ),
    )


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _contract(*, delivers: str = '["AC1"]') -> str:
    text = FIXTURE.read_text(encoding="utf-8").replace("@PYTEST@", PYTEST)
    one_criterion = text.replace(
        '      - id: "AC2"\n        statement: "AC2: the second behaviour"\n', ""
    )
    assert one_criterion != text
    return one_criterion.replace('["AC1", "AC2"]', delivers)


def _repo(
    tmp_path: Path,
    *,
    contract: str | None = None,
    selector: bool = True,
    selected_test: str = "def test_selected():\n    assert True\n",
    push: bool = True,
) -> Path:
    remote = tmp_path / "remote.git"
    subprocess.run(
        ["git", "init", "--bare", "-q", str(remote)],
        check=True,
        env=scrub_git_location_env(os.environ),
    )
    root = tmp_path / "omnimarket"
    subprocess.run(
        ["git", "init", "-q", "-b", "dev", str(root)],
        check=True,
        env=scrub_git_location_env(os.environ),
    )
    _git(root, "config", "user.email", "fixture@example.invalid")
    _git(root, "config", "user.name", "fixture")
    _git(root, "remote", "add", "origin", str(remote))
    _write(root, ".gitignore", "__pycache__/\n.pytest_cache/\n.onex_state/\n")
    _write(root, "value.txt", "1\n")
    _write(root, "tests/test_value.py", "def test_value():\n    assert True\n")
    if selector:
        _write(root, "scripts/__init__.py", "")
        _write(root, "scripts/ci/__init__.py", "")
        _write(root, "scripts/ci/detect_test_paths.py", SELECTOR)
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "base")
    _git(root, "push", "-q", "origin", "dev")
    _git(root, "switch", "-qc", "change")
    _write(root, "value.txt", "2\n")
    _write(root, "tests/test_selected.py", selected_test)
    if contract is not None:
        _write(root, "contracts/OMN-1.yaml", contract)
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "change")
    if push:
        _git(root, "push", "-qu", "origin", "change")
    return root


class _Store:
    """The settings store's read side: one record, none, or an unreachable store."""

    def __init__(
        self, document: dict[str, JsonValue] | None = None, *, broken: bool = False
    ) -> None:
        self._document = document
        self._broken = broken

    async def read_current(self, overlay_id: str) -> dict[str, JsonValue] | None:
        if self._broken:
            raise ConnectionError("fixture store unreachable")
        return None if self._document is None else {"document": self._document}


def _check(
    root: Path, *, policy: ModelRsdHandoverCheckPolicy | None = None
) -> ModelRsdHandoverCheckResult:
    return HandlerRsdHandoverCheck().handle(
        build_request("OMN-1", str(root), "origin/dev", policy, _Store())
    )


def _policy(**update: object) -> ModelRsdHandoverCheckPolicy:
    return load_policy().model_copy(update=update)


def test_selects_the_repository_selectors_tests(tmp_path: Path) -> None:
    root = _repo(tmp_path, contract=_contract())
    result = _check(root, policy=_policy())

    assert result.line == "RSD-HANDOVER READY", result
    assert "tests passed: tests/test_selected.py" in result.notes
    called = (root / ".git/selector-args").read_text()
    assert "--ref-name change" in called
    assert "--event-name pull_request --feature-flag on" in called


def test_selects_and_names_a_failing_selected_test(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        contract=_contract(),
        selected_test="def test_selected():\n    assert False\n",
    )
    result = _check(root, policy=_policy())

    assert result.verdict is EnumHandoverVerdict.NOT_READY, result
    assert result.line == (
        "RSD-HANDOVER NOT-READY item=tests/test_selected.py::test_selected"
    )
    assert "assert False" in result.tail


def test_selects_the_changed_test_files_without_a_selector(tmp_path: Path) -> None:
    root = _repo(tmp_path, contract=_contract(), selector=False)
    result = _check(root, policy=_policy())

    assert result.verdict is EnumHandoverVerdict.READY, result
    assert any("no test selector" in note for note in result.notes)
    assert "tests passed: tests/test_selected.py" in result.notes


@pytest.mark.parametrize("state", ["dirty", "unpushed"])
def test_selects_nothing_in_a_dirty_or_unpushed_worktree(
    tmp_path: Path, state: str
) -> None:
    root = _repo(tmp_path, contract=_contract(), push=state != "unpushed")
    if state == "dirty":
        _write(root, "value.txt", "3\n")
    result = _check(root, policy=_policy())

    assert result.verdict is EnumHandoverVerdict.CANNOT_CHECK, result
    assert not (root / ".git/selector-args").exists()


def test_recorded_contract_fault_names_the_unbound_delivered_label(
    tmp_path: Path,
) -> None:
    contract = FIXTURE.read_text(encoding="utf-8").replace("@PYTEST@", PYTEST)
    root = _repo(tmp_path, contract=contract)
    result = _check(root, policy=_policy())

    assert result.line == (
        "RSD-HANDOVER NOT-READY item=contracts/OMN-1.yaml:unbound:AC2"
    ), result


def test_recorded_contract_fault_in_an_evidence_command(tmp_path: Path) -> None:
    contract = _contract().replace("tests/test_value.py", "tests/test_absent.py")
    root = _repo(tmp_path, contract=contract)
    result = _check(root, policy=_policy())

    assert result.line == "RSD-HANDOVER NOT-READY item=dod-fixture-value", result
    assert result.tail


def test_cannot_check_a_missing_contract(tmp_path: Path) -> None:
    result = _check(_repo(tmp_path), policy=_policy())

    assert result.line == (
        "RSD-HANDOVER CANNOT-CHECK why=missing contract contracts/OMN-1.yaml"
    )


def test_cannot_check_a_refused_command(tmp_path: Path) -> None:
    contract = _contract().replace(PYTEST, "no-such-tool-rsd-fixture")
    result = _check(_repo(tmp_path, contract=contract), policy=_policy())

    assert result.verdict is EnumHandoverVerdict.CANNOT_CHECK, result


def test_cannot_check_past_the_time_limit(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        contract=_contract(),
        selected_test="import time\n\n\ndef test_selected():\n    time.sleep(60)\n",
    )
    result = _check(root, policy=_policy(time_limit_s=8.0))

    assert result.verdict is EnumHandoverVerdict.CANNOT_CHECK, result
    assert "time limit" in result.why


def test_cannot_check_time_limit_comes_from_the_settings_store() -> None:
    policy = load_policy()

    assert policy.time_limit_s == 1800
    assert resolve_time_limit_s(policy, _Store()) == 1800
    assert resolve_time_limit_s(policy, _Store({"time_limit_s": 5})) == 5


def test_cannot_check_with_an_unreachable_settings_store(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    resolve = runtime.resolve_time_limit_s
    monkeypatch.setattr(
        runtime,
        "resolve_time_limit_s",
        lambda policy, _given: resolve(policy, _Store(broken=True)),
    )

    code = runtime.main(
        ["--ticket", "OMN-1", "--worktree", str(tmp_path), "--base", "origin/dev"]
    )

    assert code == 2
    assert "RSD-HANDOVER CANNOT-CHECK why=" in capsys.readouterr().out


def test_the_command_line_prints_the_verdict(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "omnimarket.nodes.node_rsd_handover_check_effect",
            "--ticket",
            "OMN-1",
            "--worktree",
            str(root),
            "--base",
            "origin/dev",
        ],
        capture_output=True,
        text=True,
        check=False,
        cwd=tmp_path,
        env=scrub_git_location_env(os.environ),
        timeout=180,
    )

    assert done.returncode == 2, done.stdout + done.stderr
    assert (
        "RSD-HANDOVER CANNOT-CHECK why=missing contract contracts/OMN-1.yaml"
        in done.stdout.splitlines()
    )
