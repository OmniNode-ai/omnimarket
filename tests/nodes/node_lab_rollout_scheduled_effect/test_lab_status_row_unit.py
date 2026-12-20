# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The status row of a hand-run branch deploy takes the unit's declared environment, or refuses by name (OMN-27589)."""

from __future__ import annotations

import io
import json
import stat
from collections.abc import Mapping
from contextlib import redirect_stderr
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from omnimarket.nodes.node_lab_rollout_scheduled_effect import (
    runtime_lab_rollout_status,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.adapter_lab_rollout_ports import (
    LabRolloutContext,
    ModelCommandResult,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.container.container_lab_rollout_scheduled import (
    load_lab_branch_deploy_settings,
    load_lab_rollout_keys,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.models import (
    EnumBranchDeployVerdict,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.runtime_lab_branch_deploy import (
    BranchDeploy,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.runtime_lab_rollout_tick import (
    StoreSettingsReader,
)

from .test_lab_branch_deploy import SHA, T0, FakeLab, _store

pytestmark = pytest.mark.unit

APPEND = "ONEX_LEDGER_BUS_APPEND_COMMAND"
UNIT = "lab-rollout.service"


@dataclass
class UnitLab(FakeLab):
    """The lab with a fake ``systemctl`` and a status command that runs the real status verb over an empty environment."""

    unit_environment: str = ""
    rows: list[str] = field(default_factory=list)

    def run(
        self, argv: tuple[str, ...], *, env: Mapping[str, str], stdin: str | None = None
    ) -> ModelCommandResult:
        if argv[0] == "systemctl":
            self.calls.append(argv)
            return ModelCommandResult(returncode=0, stdout=self.unit_environment + "\n")
        if argv[0] == "lab-status":
            self.calls.append(argv)
            captured = io.StringIO()
            with redirect_stderr(captured):
                code = runtime_lab_rollout_status.main(stdin_text=stdin, environ=env)
            return ModelCommandResult(returncode=code, stderr=captured.getvalue())
        return super().run(argv, env=env, stdin=stdin)


def _appender(tmp_path: Path) -> Path:
    script = tmp_path / "append.sh"
    script.write_text(f'#!/bin/sh\ncat >> "{tmp_path}/rows.txt"\n', encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return script


def _deploy(lab: UnitLab, state: Path, unit: str | None) -> BranchDeploy:
    ctx = LabRolloutContext(StoreSettingsReader(_store()), load_lab_rollout_keys(), lab)
    return BranchDeploy(
        ctx,
        lab,
        settings=load_lab_branch_deploy_settings(),
        registry_root=Path("/registry"),
        state_dir=state,
        clock=lambda: T0,
        docker=lab.docker,
        unit=unit,
    )


def test_status_verb_refuses_at_once_when_no_append_command_is_set() -> None:
    row = (
        '{"namespace":"lab-dev","from_tag":"a","to_tag":"b","verdict":"rolled",'
        f'"at":"{T0.isoformat()}","detail":"x"}}'
    )
    captured = io.StringIO()
    with redirect_stderr(captured):
        code = runtime_lab_rollout_status.main(stdin_text=row, environ={})
    assert code == 1
    assert (
        captured.getvalue().strip()
        == f"{APPEND} is not set; start the verb with --unit <unit>"
    )


def test_run_with_unit_applies_the_unit_environment_and_writes_the_row(
    tmp_path: Path,
) -> None:
    script = _appender(tmp_path)
    lab = UnitLab(unit_environment=f"FOO=bar {APPEND}={script}")
    result = _deploy(lab, tmp_path, UNIT).deploy(SHA, 4)
    assert result.verdict is EnumBranchDeployVerdict.DEPLOYED, result.detail
    assert result.status_row == "written"
    assert result.status_row_error == ""
    assert ("systemctl", "--user", "show", "-p", "Environment", "--value", UNIT) in (
        lab.calls
    )
    assert "STATUS" in (tmp_path / "rows.txt").read_text(encoding="utf-8")


def test_run_without_unit_refuses_with_the_named_variable_and_says_so_in_the_result(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lab = UnitLab()
    result = _deploy(lab, tmp_path, None).deploy(SHA, 4)
    assert result.status_row == "not-written"
    assert result.status_row_error.startswith("LabRolloutCommandError: ")
    assert f"{APPEND} is not set; start the verb with --unit <unit>" in (
        result.status_row_error
    )
    assert "\n" not in result.status_row_error
    err = capsys.readouterr().err
    assert f"LabRolloutCommandError: lab-status exited 1: {APPEND} is not set" in err
    payload = json.loads(result.model_dump_json())
    assert payload["status_row"] == "not-written"
