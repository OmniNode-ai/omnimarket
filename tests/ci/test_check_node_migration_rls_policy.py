# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Tests for the node migration RLS policy presence gate (OMN-24286)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from omnimarket.models.migration_rls_policy.model_migration_rls_policy_request import (
    ModelMigrationFile,
    ModelMigrationRlsPolicyRequest,
)
from omnimarket.nodes.node_migration_rls_policy_check_compute.handlers.handler_migration_rls_policy_check import (
    HandlerMigrationRlsPolicyCheck,
    violations_for,
)
from omnimarket.nodes.node_migration_rls_policy_check_compute.runtime_migration_rls_policy_check import (
    main,
)

_POLICY = (
    "CREATE POLICY tenant_isolation ON public.experiment_arm_results\n"
    "  FOR ALL USING (tenant_id = current_setting('app.tenant_id', true)::uuid);\n"
)
_ENABLE = "ALTER TABLE public.experiment_arm_results ENABLE ROW LEVEL SECURITY;\n"
_REPO_ROOT = Path(__file__).resolve().parents[2]


def _write(root: Path, name: str, body: str) -> None:
    migrations = root / "src" / "omnimarket" / "nodes" / "node_x" / "migrations"
    migrations.mkdir(parents=True, exist_ok=True)
    (migrations / name).write_text(body)


@pytest.mark.unit
def test_enable_without_policy_is_refused_with_rule_a() -> None:
    found = violations_for(Path("0003.sql"), _ENABLE)
    assert len(found) == 1
    assert "RULE A" in found[0]
    assert "experiment_arm_results" in found[0]


@pytest.mark.unit
def test_enable_with_policy_in_same_file_passes() -> None:
    assert violations_for(Path("0003.sql"), _ENABLE + _POLICY) == []


@pytest.mark.unit
def test_force_without_policy_is_refused() -> None:
    sql = "ALTER TABLE t FORCE ROW LEVEL SECURITY;\n"
    assert len(violations_for(Path("f.sql"), sql)) == 1


@pytest.mark.unit
def test_policy_named_only_in_a_comment_does_not_count() -> None:
    sql = _ENABLE + "-- CREATE POLICY tenant_isolation ON experiment_arm_results;\n"
    assert len(violations_for(Path("f.sql"), sql)) == 1


@pytest.mark.unit
def test_policy_for_another_relation_does_not_count() -> None:
    sql = _ENABLE + "CREATE POLICY p ON other_table USING (true);\n"
    assert len(violations_for(Path("f.sql"), sql)) == 1


@pytest.mark.unit
def test_disable_and_no_force_are_not_enforcement() -> None:
    sql = (
        "ALTER TABLE t DISABLE ROW LEVEL SECURITY;\n"
        "ALTER TABLE t NO FORCE ROW LEVEL SECURITY;\n"
    )
    assert violations_for(Path("f.sql"), sql) == []


@pytest.mark.unit
def test_runtime_walks_every_node_migration_dir(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(tmp_path, "0000_ok.sql", _ENABLE + _POLICY)
    _write(tmp_path, "0001_bad.sql", _ENABLE)
    assert main(["--root", str(tmp_path)]) == 1
    printed = capsys.readouterr().out.splitlines()
    assert len(printed) == 1
    assert "0001_bad.sql" in printed[0]


@pytest.mark.unit
def test_main_exit_codes(tmp_path: Path) -> None:
    _write(tmp_path, "0000_ok.sql", _ENABLE + _POLICY)
    assert main(["--root", str(tmp_path)]) == 0
    _write(tmp_path, "0001_bad.sql", _ENABLE)
    assert main(["--root", str(tmp_path)]) == 1


@pytest.mark.unit
def test_experiment_result_projection_0003_carries_its_own_policy() -> None:
    path = (
        _REPO_ROOT
        / "src/omnimarket/nodes/node_projection_experiment_result/migrations"
        / "0003_enable_rls_experiment_arm_results.sql"
    )
    assert violations_for(path, path.read_text()) == []


@pytest.mark.unit
def test_every_checked_in_node_migration_passes_rule_a() -> None:
    assert main(["--root", str(_REPO_ROOT)]) == 0


_COMPLETED_TOPIC = "onex.evt.omnimarket.migration-rls-policy-check-completed.v1"
_FAILED_TOPIC = "onex.evt.omnimarket.migration-rls-policy-check-failed.v1"


@pytest.mark.unit
def test_contract_declares_both_terminal_events() -> None:
    contract_path = (
        _REPO_ROOT
        / "src/omnimarket/nodes/node_migration_rls_policy_check_compute"
        / "contract.yaml"
    )
    contract = yaml.safe_load(contract_path.read_text())
    assert contract["event_bus"]["publish_topics"] == [
        _COMPLETED_TOPIC,
        _FAILED_TOPIC,
    ]
    assert contract["runtime_dispatch"]["terminal_events"] == {
        "success": _COMPLETED_TOPIC,
        "failure": _FAILED_TOPIC,
    }
    assert contract["terminal_event"] == _COMPLETED_TOPIC


@pytest.mark.unit
def test_handler_sets_failure_cause_only_when_violations_found() -> None:
    handler = HandlerMigrationRlsPolicyCheck()
    bad = handler.handle(
        ModelMigrationRlsPolicyRequest(
            files=(ModelMigrationFile(path="a/0001_x.sql", sql=_ENABLE),)
        )
    )
    assert not bad.clean
    assert bad.terminal_failure_cause == "rls-without-policy"
    good = handler.handle(
        ModelMigrationRlsPolicyRequest(
            files=(ModelMigrationFile(path="a/0001_x.sql", sql=_ENABLE + _POLICY),)
        )
    )
    assert good.clean
    assert good.terminal_failure_cause is None
