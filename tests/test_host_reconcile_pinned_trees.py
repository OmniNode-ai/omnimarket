# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Pinned-tree reconciliation facts for HandlerHostReconcileEffect."""

import importlib
import json
import os
import socket
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from tests.test_host_reconcile_effect import (
    RecordingEvaluator,
    RecordingPublisher,
    command,
    handler,
    run_git,
    setup_workspace,
)

pytestmark = pytest.mark.unit


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def _write_installed_record(
    root: Path,
    directory: str,
    unit: str,
    *,
    project: str,
    project_is_canonical: bool = False,
    revision: str = "abc123",
    held: bool = False,
    branch_install: dict | None = None,
) -> Path:
    """Write a ``.installed.json`` record under ``<root>/.onex_state/<dir>/``."""
    state_dir = root / ".onex_state" / directory
    state_dir.mkdir(parents=True, exist_ok=True)
    record: dict = {
        "unit": unit,
        "project": project,
        "project_is_canonical": project_is_canonical,
        "revision": revision,
    }
    if held:
        record["held"] = True
    if branch_install is not None:
        record["branch_install"] = branch_install
    path = state_dir / f"{unit}.installed.json"
    path.write_text(json.dumps(record), encoding="utf-8")
    return path


def _create_side_branch_clone(
    tmp_path: Path,
    root: Path,
    *,
    behind: int = 1,
) -> tuple[Path, str]:
    """Clone the workspace remote onto a side branch one commit behind origin/dev.

    Returns ``(clone_path, head_revision)``.
    """
    _advance_origin(tmp_path, count=behind)
    clone = tmp_path / "side_clone"
    remote = tmp_path / "remote.git"
    run_git(tmp_path, "clone", str(remote), str(clone))
    run_git(clone, "checkout", "-b", "side-feature", f"origin/dev~{behind}")
    return clone, run_git(clone, "rev-parse", "HEAD")


def _advance_origin(tmp_path: Path, count: int = 1) -> None:
    """Push *count* new commits to origin/dev from the seed clone."""
    seed = tmp_path / "seed"
    for i in range(count):
        (seed / f"advance_{i}").write_text(f"advance {i}\n")
        run_git(seed, "add", "-A")
        run_git(
            seed,
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture",
            "commit",
            "-m",
            f"advance {i}",
        )
        run_git(seed, "push", "origin", "dev")
    # The canonical clone sync keeps the workspace clone current.
    run_git(tmp_path / "workspace" / "omnimarket", "fetch", "origin")


def _make_dirty(clone: Path) -> None:
    """Leave an untracked file in *clone* so ``git status --porcelain`` is non-empty."""
    (clone / "untracked.txt").write_text("dirty\n")


def _rerender_recorder(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Monkeypatch ``_ReconcilePass.rerender`` and return the call log."""
    from omnimarket.nodes.node_host_reconcile_effect.handlers import (
        handler_host_reconcile_effect as mod,
    )

    calls: list[str] = []

    def _fake_rerender(self, unit: str) -> bool:
        calls.append(unit)
        return True

    monkeypatch.setattr(mod._ReconcilePass, "rerender", _fake_rerender)
    return calls


def _pinned_rows(result) -> tuple:
    """Extract ``pinned_trees`` from the run result, tolerating absence."""
    return getattr(result, "pinned_trees", ())


def _row_for(rows: tuple, unit: str):
    return next((r for r in rows if r.unit == unit), None)


# --------------------------------------------------------------------------- #
# Case 1: eligible tree behind origin/dev → rerender called, action "rerendered"
# --------------------------------------------------------------------------- #


def test_pinned_tree_reconcile_eligible_tree_behind_dev_is_rerendered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = setup_workspace(tmp_path, monkeypatch)
    clone, head = _create_side_branch_clone(tmp_path, root)

    _write_installed_record(
        root,
        "omnibase_infra",
        "omnibase-core",
        project=str(clone),
        project_is_canonical=False,
        revision=head,
    )

    rerender_calls = _rerender_recorder(monkeypatch)
    result = handler(RecordingEvaluator(), RecordingPublisher()).handle(
        command(root, "repair")
    )

    rows = _pinned_rows(result)
    row = _row_for(rows, "omnibase-core")
    assert row is not None
    assert row.action == "rerendered"
    assert row.behind_dev == 1
    assert rerender_calls == ["omnibase-core"]


# --------------------------------------------------------------------------- #
# Case 2: held tree → not rerendered, action "held"
# --------------------------------------------------------------------------- #


def test_pinned_tree_reconcile_skips_held_tree_is_not_rerendered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = setup_workspace(tmp_path, monkeypatch)
    clone, head = _create_side_branch_clone(tmp_path, root)

    _write_installed_record(
        root,
        "omnibase_infra",
        "omnibase-core",
        project=str(clone),
        project_is_canonical=False,
        revision=head,
        held=True,
    )

    rerender_calls = _rerender_recorder(monkeypatch)
    result = handler(RecordingEvaluator(), RecordingPublisher()).handle(
        command(root, "repair")
    )

    rows = _pinned_rows(result)
    row = _row_for(rows, "omnibase-core")
    assert row is not None
    assert row.action == "held"
    assert rerender_calls == []


# --------------------------------------------------------------------------- #
# Case 3: dirty tree → action "dirty", not rerendered
# --------------------------------------------------------------------------- #


def test_pinned_tree_reconcile_skips_dirty_tree_is_not_rerendered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = setup_workspace(tmp_path, monkeypatch)
    clone, head = _create_side_branch_clone(tmp_path, root)
    _make_dirty(clone)

    _write_installed_record(
        root,
        "omnibase_infra",
        "omnibase-core",
        project=str(clone),
        project_is_canonical=False,
        revision=head,
    )

    rerender_calls = _rerender_recorder(monkeypatch)
    result = handler(RecordingEvaluator(), RecordingPublisher()).handle(
        command(root, "repair")
    )

    rows = _pinned_rows(result)
    row = _row_for(rows, "omnibase-core")
    assert row is not None
    assert row.action == "dirty"
    assert rerender_calls == []


# --------------------------------------------------------------------------- #
# Case 4: unexpired branch_install → action "unexpired"
# --------------------------------------------------------------------------- #


def test_pinned_tree_reconcile_skips_unexpired_branch_install_is_not_rerendered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = setup_workspace(tmp_path, monkeypatch)
    clone, head = _create_side_branch_clone(tmp_path, root)

    # A branch with a change of its own that dev does not have.
    head = _commit(clone, "own_change", "unmerged\n", "unmerged branch change")
    run_git(clone, "push", "origin", "side-feature")
    run_git(root / "omnimarket", "fetch", "origin")

    future = (datetime.now(UTC) + timedelta(hours=6)).strftime("%Y-%m-%dT%H:%M:%SZ")
    _write_installed_record(
        root,
        "omnibase_infra",
        "omnibase-core",
        project=str(clone),
        project_is_canonical=False,
        revision=head,
        branch_install={"expires_at": future},
    )

    rerender_calls = _rerender_recorder(monkeypatch)
    result = handler(RecordingEvaluator(), RecordingPublisher()).handle(
        command(root, "repair")
    )

    rows = _pinned_rows(result)
    row = _row_for(rows, "omnibase-core")
    assert row is not None
    assert row.action == "unexpired"
    assert rerender_calls == []


# --------------------------------------------------------------------------- #
# Case 5: record naming a project path that is not a git checkout → "unreadable"
# --------------------------------------------------------------------------- #


def test_pinned_tree_reconcile_skips_unreadable_project_path_is_not_rerendered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = setup_workspace(tmp_path, monkeypatch)
    _advance_origin(tmp_path, count=1)

    not_a_clone = tmp_path / "not_a_git_repo"
    not_a_clone.mkdir()

    _write_installed_record(
        root,
        "omnibase_infra",
        "omnibase-core",
        project=str(not_a_clone),
        project_is_canonical=False,
        revision="deadbeef",
    )

    rerender_calls = _rerender_recorder(monkeypatch)
    result = handler(RecordingEvaluator(), RecordingPublisher()).handle(
        command(root, "repair")
    )

    rows = _pinned_rows(result)
    row = _row_for(rows, "omnibase-core")
    assert row is not None
    assert row.action == "unreadable"
    assert rerender_calls == []


# --------------------------------------------------------------------------- #
# Case 6: project_is_canonical true → no row emitted
# --------------------------------------------------------------------------- #


def test_pinned_tree_reconcile_canonical_project_produces_no_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = setup_workspace(tmp_path, monkeypatch)
    clone, head = _create_side_branch_clone(tmp_path, root)

    _write_installed_record(
        root,
        "omnibase_infra",
        "omnibase-core",
        project=str(clone),
        project_is_canonical=True,
        revision=head,
    )

    rerender_calls = _rerender_recorder(monkeypatch)
    result = handler(RecordingEvaluator(), RecordingPublisher()).handle(
        command(root, "repair")
    )

    rows = _pinned_rows(result)
    row = _row_for(rows, "omnibase-core")
    assert row is None
    assert rerender_calls == []


# --------------------------------------------------------------------------- #
# Case 7: mode "check" with an eligible tree → action "stale", rerender not called
# --------------------------------------------------------------------------- #


def test_pinned_tree_reconcile_check_mode_eligible_tree_is_stale_not_rerendered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = setup_workspace(tmp_path, monkeypatch)
    clone, head = _create_side_branch_clone(tmp_path, root)

    _write_installed_record(
        root,
        "omnibase_infra",
        "omnibase-core",
        project=str(clone),
        project_is_canonical=False,
        revision=head,
    )

    rerender_calls = _rerender_recorder(monkeypatch)
    result = handler(RecordingEvaluator(), RecordingPublisher()).handle(
        command(root, "check")
    )

    rows = _pinned_rows(result)
    row = _row_for(rows, "omnibase-core")
    assert row is not None
    assert row.action == "stale"
    assert row.behind_dev == 1
    assert rerender_calls == []


# --------------------------------------------------------------------------- #
# A branch install returns to the canonical clone once its branch has merged
# --------------------------------------------------------------------------- #


def _commit(repo: Path, name: str, text: str, subject: str) -> str:
    (repo / name).write_text(text)
    run_git(repo, "add", "-A")
    run_git(
        repo,
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture",
        "commit",
        "-m",
        subject,
    )
    return run_git(repo, "rev-parse", "HEAD")


def _branch_install(
    tmp_path: Path, root: Path, *, merge: bool, later_edit: bool = False
) -> Path:
    """A unit on a branch checkout with an unexpired install; the branch is pushed and dev moves on.

    ``merge`` squash-merges the branch to dev; ``later_edit`` then edits the same file on dev again.
    """
    seed = tmp_path / "seed"
    run_git(seed, "checkout", "-b", "fix")
    _commit(seed, "fix.py", "one\n", "first half")
    head = _commit(seed, "fix.py", "one\ntwo\n", "second half")
    run_git(seed, "push", "origin", "fix")
    run_git(seed, "checkout", "dev")
    if merge:
        _commit(seed, "fix.py", "one\ntwo\n", "the branch change (#8430)")
    if later_edit:
        _commit(seed, "fix.py", "one\ntwo changed\n", "edit after merge (#8440)")
    _commit(seed, "other", "x\n", "a fix the unit lacks (#8444)")
    run_git(seed, "push", "origin", "dev")
    canonical = root / "omnimarket"
    run_git(canonical, "fetch", "origin")
    checkout = tmp_path / "branch-checkout"
    run_git(tmp_path, "clone", "--no-checkout", str(canonical), str(checkout))
    run_git(checkout, "checkout", "--detach", head)
    future = (datetime.now(UTC) + timedelta(hours=60)).strftime("%Y-%m-%dT%H:%M:%SZ")
    _write_installed_record(
        root,
        "lane-pr-open",
        "lane-pr-open",
        project=str(checkout),
        revision=head,
        branch_install={"expires_at": future},
    )
    return checkout


def _drift_lines(result) -> list[str]:
    return [d for d in result.diagnostics if d.startswith("drift: ")]


@pytest.mark.parametrize("later_edit", [False, True], ids=["squash", "edited-after"])
def test_branch_install_returns_after_merge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, later_edit: bool
) -> None:
    root = setup_workspace(tmp_path, monkeypatch)
    _branch_install(tmp_path, root, merge=True, later_edit=later_edit)
    calls = _rerender_recorder(monkeypatch)

    result = handler(RecordingEvaluator(), RecordingPublisher()).handle(
        command(root, "repair")
    )

    row = _row_for(_pinned_rows(result), "lane-pr-open")
    assert row is not None
    assert row.action == "rerendered"
    assert row.merged is True
    assert calls == ["lane-pr-open"]
    assert _drift_lines(result) == []


def test_branch_install_returns_after_merge_drift_line_until_it_has(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = setup_workspace(tmp_path, monkeypatch)
    checkout = _branch_install(tmp_path, root, merge=False)
    calls = _rerender_recorder(monkeypatch)

    result = handler(RecordingEvaluator(), RecordingPublisher()).handle(
        command(root, "repair")
    )

    row = _row_for(_pinned_rows(result), "lane-pr-open")
    assert row is not None
    assert (row.action, row.merged, calls) == ("unexpired", False, [])
    (line,) = _drift_lines(result)
    assert "unit=lane-pr-open" in line
    assert f"checkout={checkout}" in line
    assert "a fix the unit lacks (#8444)" in line


def test_branch_install_returns_after_merge_check_mode_reports_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = setup_workspace(tmp_path, monkeypatch)
    _branch_install(tmp_path, root, merge=True)
    calls = _rerender_recorder(monkeypatch)

    result = handler(RecordingEvaluator(), RecordingPublisher()).handle(
        command(root, "check")
    )

    row = _row_for(_pinned_rows(result), "lane-pr-open")
    assert row is not None
    assert (row.action, calls) == ("stale", [])
    assert "a fix the unit lacks (#8444)" in _drift_lines(result)[0]


def test_branch_install_returns_after_merge_reports_why_a_re_render_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.nodes.node_host_reconcile_effect.handlers import (
        handler_host_reconcile_effect as mod,
    )

    root = setup_workspace(tmp_path, monkeypatch)
    _branch_install(tmp_path, root, merge=True)
    real = mod._ReconcilePass.command

    def _command(self, args, **kwargs):
        if mod._INSTALLER_MODULE in args:
            return subprocess.CompletedProcess(
                args, 1, json.dumps({"stderr": "no such root"}), ""
            )
        return real(self, args, **kwargs)

    monkeypatch.setattr(mod._ReconcilePass, "command", _command)
    result = handler(RecordingEvaluator(), RecordingPublisher()).handle(
        command(root, "repair")
    )

    assert any("no such root" in d for d in result.diagnostics)
    assert "action=rerender-failed" in _drift_lines(result)[0]


def test_branch_install_returns_after_merge_replays_the_installed_inputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A re-render naming only the unit takes its host and roots from the installed unit."""
    from omnimarket.nodes.node_host_installer_registry_units.handlers.installed_inputs import (
        with_installed_inputs,
    )
    from omnimarket.nodes.node_host_installer_registry_units.models.model_registry_units import (
        ModelRegistryUnitsRequest,
    )

    monkeypatch.delenv("ONEX_LEDGER_HOST_NAME", raising=False)
    units = tmp_path / ".config/systemd/user"
    units.mkdir(parents=True)
    (units / "onex-lane-pr-open.service").write_text(
        "[Service]\n"
        'Environment="WORKSPACE=/cfg" "ROOTS=/ov:/ov2:/market/plugins/extra"\n'
    )
    (units / "onex-other.service").write_text(
        '[Service]\nEnvironment="ONEX_LEDGER_HOST_NAME=labhost"\n'
    )
    unit = {
        "label": "onex-lane-pr-open",
        "environment": {
            "WORKSPACE": "{workspace_config_root}",
            "ROOTS": "{overlays_root}:{marketplace_root}/plugins/extra",
        },
    }
    bare = ModelRegistryUnitsRequest(
        unit="lane-pr-open", home=str(tmp_path), registry_root=str(tmp_path)
    )

    filled = with_installed_inputs(bare, unit)

    assert filled.host_name == filled.ledger_host_name == "labhost"
    assert filled.workspace_config_root == "/cfg"
    assert filled.marketplace_root == "/market"
    named = bare.model_copy(update={"workspace_config_root": "/mine"})
    assert with_installed_inputs(named, unit).workspace_config_root == "/mine"


def test_branch_install_returns_after_merge_fills_the_recovered_host_name(
    tmp_path: Path,
) -> None:
    """The host name read from the installed unit fills the unit's ``{host_name}`` variable."""
    from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
        HandlerRegistryUnits,
    )
    from omnimarket.nodes.node_host_installer_registry_units.models.model_registry_units import (
        ModelRegistryUnitsRequest,
    )

    request = ModelRegistryUnitsRequest(
        unit="lane-pr-open",
        home=str(tmp_path),
        registry_root=str(tmp_path),
        host_name="labhost",
    )

    filled = HandlerRegistryUnits().environment(
        request, {"environment": {"HOST": "{host_name}"}}
    )

    assert filled == {"HOST": "labhost"}


# --------------------------------------------------------------------------- #
# Recorded state of 2026-12-16: the staged lab queue worker tree
# --------------------------------------------------------------------------- #

RECORDED_STATE = (
    Path(__file__).parent / "fixtures" / "pinned_tree_recorded_state_2026-12-16.json"
)


def test_pinned_tree_recorded_state_worker_tree_follows_merges(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The recorded worker tree (HEAD b0390f0916, no ancestor of #8008, no held key) is re-rendered."""
    recorded = json.loads(RECORDED_STATE.read_text(encoding="utf-8"))
    assert recorded["head"] == "b0390f0916"
    assert recorded["missing_ancestor"] == "df57a51d2f"
    assert "held" not in recorded["install_record"]
    assert "branch_install" not in recorded["install_record"]

    root = setup_workspace(tmp_path, monkeypatch)
    clone, head = _create_side_branch_clone(tmp_path, root)
    unit = recorded["install_record"]["unit"]
    _write_installed_record(
        root,
        "lab-queue-worker",
        unit,
        project=str(clone),
        project_is_canonical=recorded["install_record"]["project_is_canonical"],
        revision=head,
    )

    rerender_calls = _rerender_recorder(monkeypatch)
    result = handler(RecordingEvaluator(), RecordingPublisher()).handle(
        command(root, "repair")
    )

    row = _row_for(_pinned_rows(result), unit)
    assert row is not None
    assert row.action == "rerendered"
    assert (row.behind_dev or 0) > 0
    assert rerender_calls == [unit]


# --------------------------------------------------------------------------- #
# The pinned-tree unit, for a host whose scheduled reconcile runs another command
# --------------------------------------------------------------------------- #

_TICK = "omnimarket.nodes.node_host_reconcile_effect.runtime_pinned_tree_tick"


def _tick(root: Path, *extra: str) -> tuple[int, dict]:
    module = importlib.import_module(_TICK)
    state = root / "tick-state"
    code = module.main(
        ["--omni-home", str(root), "--state-dir", str(state), *extra],
    )
    receipt = state / "last-run.json"
    return code, json.loads(receipt.read_text()) if receipt.is_file() else {}


def test_branch_install_returns_after_merge_by_the_pinned_tree_unit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The tick re-renders a merged branch install and runs no clone or venv pass."""
    root = setup_workspace(tmp_path, monkeypatch)
    _branch_install(tmp_path, root, merge=True)
    calls = _rerender_recorder(monkeypatch)

    code, receipt = _tick(root)

    assert code == 0
    assert calls == ["lane-pr-open"]
    assert [row["action"] for row in receipt["pinned_trees"]] == ["rerendered"]
    assert not (root / ".onex-workspace-reconcile.json").exists()
    assert not (root / ".onex-reconcile-host.lock").exists()


def test_branch_install_returns_after_merge_tick_keeps_an_unmerged_branch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = setup_workspace(tmp_path, monkeypatch)
    _branch_install(tmp_path, root, merge=False)
    calls = _rerender_recorder(monkeypatch)

    code, receipt = _tick(root)

    assert (code, calls) == (0, [])
    assert any(line.startswith("drift: ") for line in receipt["diagnostics"])


@pytest.mark.parametrize("merge", [True, False], ids=["merged", "unmerged"])
def test_branch_install_returns_after_merge_check_receipt_names_unit_and_merged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, merge: bool
) -> None:
    """The receipt the host drift fix step reads from this check (OMN-24239).

    It runs the tick with ``--check`` and takes ``pinned_trees[].unit`` and ``.merged``.
    """
    root = setup_workspace(tmp_path, monkeypatch)
    _branch_install(tmp_path, root, merge=merge)
    calls = _rerender_recorder(monkeypatch)

    code, receipt = _tick(root, "--check")

    assert (code, calls) == (0, [])
    assert [(row["unit"], row["merged"]) for row in receipt["pinned_trees"]] == [
        ("lane-pr-open", merge)
    ]


def test_branch_install_returns_after_merge_tick_waits_for_a_live_reconcile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A reconcile holding the host lock is left alone: the tick changes nothing and exits 0."""
    root = setup_workspace(tmp_path, monkeypatch)
    _branch_install(tmp_path, root, merge=True)
    calls = _rerender_recorder(monkeypatch)
    lock = root / ".onex-reconcile-host.lock"
    lock.mkdir()
    (lock / "holder").write_text(
        f"pid={os.getpid()}\nhost={socket.gethostname()}\n"
        "started_at=2026-01-01T00:00:00Z\n"
    )

    code, receipt = _tick(root)

    assert (code, calls, receipt["pinned_trees"]) == (0, [], [])
    assert (lock / "holder").is_file()


def test_branch_install_returns_after_merge_pinned_tree_unit_is_declared() -> None:
    """The reconcile contract names the unit, and the installer contract renders its module."""
    repo = Path(__file__).resolve().parents[1] / "src/omnimarket/nodes"
    schedule = yaml.safe_load(
        (repo / "node_host_reconcile_effect/contract.yaml").read_text()
    )["schedule"]
    units = yaml.safe_load(
        (repo / "node_host_installer_registry_units/contract.yaml").read_text()
    )["units"]

    unit = units[schedule["pinned_trees_unit"]]

    assert (unit["platform"], unit["module"]) == ("systemd", _TICK)


@pytest.mark.parametrize(
    ("unit_file", "action"),
    [(False, "not-installed"), (True, "rerendered")],
    ids=["removed", "installed"],
)
def test_branch_install_returns_after_merge_never_brings_back_a_removed_unit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, unit_file: bool, action: str
) -> None:
    """An install record outlives a removed unit: with no scheduler file, nothing is re-rendered."""
    root = setup_workspace(tmp_path, monkeypatch)
    _branch_install(tmp_path, root, merge=True)
    record = root / ".onex_state/lane-pr-open/lane-pr-open.installed.json"
    record.write_text(
        json.dumps({**json.loads(record.read_text()), "label": "onex-lane-pr-open"})
    )
    home = tmp_path / "unit-home"
    monkeypatch.setenv("HOME", str(home))
    if unit_file:
        (home / ".config/systemd/user").mkdir(parents=True)
        # An installed unit carries the input its contract requires (OMN-27963).
        (home / ".config/systemd/user/onex-lane-pr-open.service").write_text(
            '[Service]\nEnvironment="ONEX_LEDGER_HOST_NAME=fixture-host"\n'
        )
    calls = _rerender_recorder(monkeypatch)

    code, receipt = _tick(root)

    assert code == 0
    assert [row["action"] for row in receipt["pinned_trees"]] == [action]
    assert calls == (["lane-pr-open"] if unit_file else [])


# --------------------------------------------------------------------------- #
# The re-render request is one the real installer accepts
# --------------------------------------------------------------------------- #

_LANE_PR_OPEN_UNIT_ENV = (
    '"HOME={home}" "OMNI_HOME={root}" '
    '"ONEX_WORKSPACE_CONFIG_ROOT={config_root}" "ONEX_LEDGER_HOST_NAME=fixture-host" '
    '"ONEX_SKILL_OVERLAY_ROOTS={root}/site-config"'
)


def _write_lane_pr_open_fixture(
    tmp_path: Path, root: Path, *, rendered: bool
) -> tuple[Path, Path]:
    """A pinned ``lane-pr-open`` install: its record and its service file, filled when ``rendered``.

    The unit's contract requires ONEX_LEDGER_HOST_NAME and names ONEX_WORKSPACE_CONFIG_ROOT, and the
    record holds ``config_inputs`` ``{}``: both values live only in the rendered file.
    """
    config_root = tmp_path / "config_root"
    config_root.mkdir()
    clone, head = _create_side_branch_clone(tmp_path, root)
    home = Path.home()
    _write_installed_record(
        root,
        "lane-pr-open",
        "lane-pr-open",
        project=str(clone),
        project_is_canonical=False,
        revision=head,
    )
    record = root / ".onex_state/lane-pr-open/lane-pr-open.installed.json"
    record.write_text(
        json.dumps(
            {
                **json.loads(record.read_text(encoding="utf-8")),
                "label": "onex-lane-pr-open",
                "platform": "systemd",
                "config_inputs": {},
            }
        ),
        encoding="utf-8",
    )
    # The service file is there either way: a unit with none is a removed unit, which the pass
    # leaves alone. Unrendered means the file carries none of the values the request reads back.
    values = (
        "Environment="
        + _LANE_PR_OPEN_UNIT_ENV.format(home=home, root=root, config_root=config_root)
        + "\n"
        if rendered
        else ""
    )
    unit_dir = home / ".config/systemd/user"
    unit_dir.mkdir(parents=True)
    (unit_dir / "onex-lane-pr-open.service").write_text(
        "[Service]\n" + values, encoding="utf-8"
    )
    return clone, config_root


def _uv_stub_on_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """Put an executable ``uv`` first on PATH and return the PATH.

    The installer only checks that ``uv`` resolves; a runner whose PATH lacks it refuses every
    request, which would hide the refusals these tests are about.
    """
    import os
    import stat

    stub_dir = tmp_path / "stub_bin"
    stub_dir.mkdir()
    stub = stub_dir / "uv"
    stub.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
    path = f"{stub_dir}{os.pathsep}{os.environ['PATH']}"
    monkeypatch.setenv("PATH", path)
    return path


def _capture_installer_request(
    monkeypatch: pytest.MonkeyPatch,
) -> list[str]:
    """Record the request JSON the reconcile sends the installer; the installer itself does not run."""
    import subprocess

    from omnimarket.nodes.node_host_reconcile_effect.handlers import (
        handler_host_reconcile_effect as mod,
    )

    sent: list[str] = []

    def _record(self, args, **kwargs):
        if mod._INSTALLER_MODULE in args:
            sent.append(kwargs["input_text"])
            return subprocess.CompletedProcess(args, 0, "", "")
        return original(self, args, **kwargs)

    original = mod._ReconcilePass.command
    monkeypatch.setattr(mod._ReconcilePass, "command", _record)
    return sent


_INSTALLER_SHIM = (
    "import sys\n"
    "from omnimarket.nodes.node_host_installer_registry_units import __main__ as installer\n"
    "from omnimarket.nodes.node_host_installer_registry_units.handlers import handler_registry_units as units\n"
    "units.interpreter_present = lambda path: True\n"
    "sys.exit(installer.main())\n"
)


def _installer_argv(tmp_path: Path) -> list[str]:
    """The installer entry point with the host interpreter check answered true.

    The unit names system interpreters by absolute path; a runner image that carries other versions
    refuses the request for them, which is not what these tests read.
    """
    import sys

    shim = tmp_path / "installer_shim.py"
    shim.write_text(_INSTALLER_SHIM, encoding="utf-8")
    return [sys.executable, str(shim)]


def _run_installer_through_shim(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Make the reconcile's installer call run the shim instead of ``python -m`` on the module."""
    from omnimarket.nodes.node_host_reconcile_effect.handlers import (
        handler_host_reconcile_effect as mod,
    )

    argv = _installer_argv(tmp_path)
    original = mod._ReconcilePass.command

    def _shimmed(self, args, **kwargs):
        if mod._INSTALLER_MODULE in args:
            args = argv
        return original(self, args, **kwargs)

    monkeypatch.setattr(mod._ReconcilePass, "command", _shimmed)


def test_pinned_tree_rerender_request_passes_the_installer_dry_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os
    import subprocess

    root = setup_workspace(tmp_path, monkeypatch)
    path = _uv_stub_on_path(tmp_path, monkeypatch)
    _write_lane_pr_open_fixture(tmp_path, root, rendered=True)
    sent = _capture_installer_request(monkeypatch)
    handler(RecordingEvaluator(), RecordingPublisher()).handle(command(root, "repair"))
    assert len(sent) == 1

    request = json.loads(sent[0])
    request["mode"] = "dry-run"
    environment = {
        "HOME": os.environ["HOME"],
        "OMNI_HOME": str(root),
        "PATH": path,
    }
    done = subprocess.run(
        _installer_argv(tmp_path),
        input=json.dumps(request),
        capture_output=True,
        text=True,
        env=environment,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr


def test_pinned_tree_rerender_failure_prints_the_installer_stderr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = setup_workspace(tmp_path, monkeypatch)
    _uv_stub_on_path(tmp_path, monkeypatch)
    _write_lane_pr_open_fixture(tmp_path, root, rendered=False)
    _run_installer_through_shim(tmp_path, monkeypatch)
    monkeypatch.delenv("ONEX_LEDGER_HOST_NAME", raising=False)

    result = handler(RecordingEvaluator(), RecordingPublisher()).handle(
        command(root, "repair")
    )

    exited = [line for line in result.diagnostics if "re-render exited" in line]
    assert len(exited) == 1
    assert "the install needs host_name" in exited[0]


def test_pinned_tree_rerender_failed_row_is_not_an_in_sync_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = setup_workspace(tmp_path, monkeypatch)
    _uv_stub_on_path(tmp_path, monkeypatch)
    _write_lane_pr_open_fixture(tmp_path, root, rendered=False)
    _run_installer_through_shim(tmp_path, monkeypatch)
    monkeypatch.delenv("ONEX_LEDGER_HOST_NAME", raising=False)

    result = handler(RecordingEvaluator(), RecordingPublisher()).handle(
        command(root, "repair")
    )

    assert _row_for(result.pinned_trees, "lane-pr-open").action == "rerender-failed"
    assert not [line for line in result.diagnostics if "VERDICT: IN_SYNC" in line]
    assert [line for line in result.diagnostics if line.startswith("VERDICT: ")], (
        result.diagnostics
    )
