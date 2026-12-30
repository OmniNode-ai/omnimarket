# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The tick's seam to the verdict node, fired against fake agents (OMN-20689).

The tick driver runs ``python -m omnimarket.nodes.node_morning_tick_verdict_compute`` after the
child ends. Each fire below runs a fake agent or runner that exits 0 and leaves the run log and
files a real fire leaves; the verdict the CLI prints is what the driver receipts. Every class the
old exit-code rule receipted ``completed`` exit 0 ends non-zero here, and each has a clean twin.
"""

from __future__ import annotations

import json
import stat
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from omnimarket.models.morning_tick.model_tick_verdict import ModelVerdictPolicy
from omnimarket.nodes.node_morning_tick_verdict_compute.handlers.handler_morning_tick_verdict import (
    unresolved_workflows,
)
from omnimarket.nodes.node_morning_tick_verdict_effect.runtime_morning_tick_verdict import (
    main,
)

pytestmark = pytest.mark.unit

NODE_DIR = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_morning_tick_verdict_effect"
)
TABLE = NODE_DIR / "verdict_readers.yaml"
# The workflows the plist templates are rendered for, spelled here (a cross-repo read that
# skipped where the installer's clone is absent would be a skipped test).
PLIST_WORKFLOWS = (
    "adopt-merged",
    "dod-closeout-sweep",
    "hourly-tick",
    "hygiene-vocab-refresh",
    "linear-snapshot",
    "linear-ticket-triage",
    "merged-worktree-reaper",
    "morning-friction-sweep",
    "morning-ground-state",
    "morning-worktree-prune",
    "worktree-reconcile",
)


def _agent(path: Path, body: str) -> Path:
    path.write_text("#!/usr/bin/env bash\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def _fire(
    tmp_path: Path,
    workflow: str,
    agent_body: str,
    capsys: pytest.CaptureFixture[str],
    exit_code: int = 0,
) -> dict[str, object]:
    """Run a fake agent (stdout is the run log, the result file is its own business)."""
    log = tmp_path / "run.log"
    result_file = tmp_path / "result.txt"
    agent = _agent(tmp_path / "agent", agent_body.replace("RESULT", str(result_file)))
    with log.open("w", encoding="utf-8") as stream:
        assert subprocess.run([str(agent)], stdout=stream, check=False).returncode == 0
    assert (
        main(
            [
                "--workflow",
                workflow,
                "--phase",
                "completed",
                "--exit",
                str(exit_code),
                "--run-log",
                str(log),
                "--run-date",
                "2026-12-15",
                "--fire-id",
                "fire-1",
                "--result-file",
                str(result_file),
                "--tick-result-file",
                str(tmp_path / "tick.json"),
            ]
        )
        == 0
    )
    verdict: dict[str, object] = json.loads(
        capsys.readouterr().out.strip().splitlines()[-1]
    )
    return verdict


def test_agent_exiting_zero_with_no_result_file_is_result_invalid(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    verdict = _fire(tmp_path, "dod-closeout-sweep", 'echo "agent ran"\n', capsys)
    assert (verdict["phase"], verdict["exit"]) == ("result_invalid", 65)
    assert verdict["result_channel"] == "absent"
    assert verdict["notice_line"]


def test_result_file_with_a_failed_header_is_failed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    body = 'printf "status: failed\\n12 of 12 tickets outcome error\\n" > RESULT\n'
    verdict = _fire(tmp_path, "dod-closeout-sweep", body, capsys)
    assert (verdict["phase"], verdict["exit"]) == ("failed", 70)
    assert verdict["degraded_class"] == "workflow-failed"


def test_clean_result_file_completes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    body = 'printf "status: completed\\n0 failed\\n" > RESULT\n'
    verdict = _fire(tmp_path, "dod-closeout-sweep", body, capsys)
    assert (verdict["phase"], verdict["exit"]) == ("completed", 0)


def test_stale_snapshot_receipt_line_is_degraded(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    body = (
        'echo "linear-snapshot | stale path=/x issues=3 reason: Linear answered 429; '
        'serving the snapshot read 3601s ago"\n'
    )
    verdict = _fire(tmp_path, "linear-snapshot", body, capsys)
    assert (verdict["phase"], verdict["exit"]) == ("degraded", 70)
    assert verdict["degraded_class"] == "stale"


def test_written_snapshot_receipt_line_completes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    body = 'echo "linear-snapshot | written path=/x issues=3 with_description=1"\n'
    verdict = _fire(tmp_path, "linear-snapshot", body, capsys)
    assert (verdict["phase"], verdict["exit"]) == ("completed", 0)


def test_degraded_bus_line_over_exit_zero_is_failed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    verdict = _fire(
        tmp_path, "worktree-reconcile", 'echo "RuntimeLocal DEGRADED BUS x"\n', capsys
    )
    assert (verdict["phase"], verdict["degraded_class"]) == (
        "failed",
        "log-shows-failure",
    )


def test_node_receipt_of_the_ground_state_node_is_read_from_the_log(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    receipt = {
        "node_name": "node_morning_ground_state_orchestrator",
        "status": "success",
        "exit_code": 0,
        "result": {"date": "2026-12-15", "goal": {}},
    }
    body = f"echo '{json.dumps(receipt)}'\n"
    assert _fire(tmp_path, "morning-ground-state", body, capsys)["phase"] == "completed"
    verdict = _fire(tmp_path, "morning-ground-state", 'echo "done"\n', capsys)
    assert (verdict["phase"], verdict["exit"]) == ("result_invalid", 65)


def test_hourly_tick_with_no_result_json_is_result_invalid(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    verdict = _fire(tmp_path, "hourly-tick", 'echo "tick ran"\n', capsys)
    assert (verdict["phase"], verdict["exit"], verdict["result_channel"]) == (
        "result_invalid",
        65,
        "absent",
    )


def test_hourly_tick_result_json_of_another_fire_is_result_invalid(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "tick.json").write_text(
        json.dumps({"fire_id": "another", "phase": "completed"}), encoding="utf-8"
    )
    verdict = _fire(tmp_path, "hourly-tick", 'echo "tick ran"\n', capsys)
    assert verdict["phase"] == "result_invalid"


def test_workflow_absent_from_the_table_refuses_with_78() -> None:
    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "omnimarket.nodes.node_morning_tick_verdict_effect",
            "--check-workflow",
            "surprise-job",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 78
    assert "no verdict reader" in done.stderr


def test_table_names_resolve_for_the_check_flag() -> None:
    assert main(["--check-workflow", "hourly-tick"]) == 0


def test_every_plist_workflow_resolves_to_a_table_entry() -> None:
    policy = ModelVerdictPolicy.model_validate(yaml.safe_load(TABLE.read_text("utf-8")))
    assert unresolved_workflows(PLIST_WORKFLOWS, policy) == []


def test_unresolved_workflows_names_a_missing_row() -> None:
    policy = ModelVerdictPolicy.model_validate(yaml.safe_load(TABLE.read_text("utf-8")))
    assert unresolved_workflows(("hourly-tick", "ghost"), policy) == ["ghost"]


def test_every_exit_code_row_states_its_reason() -> None:
    rows = yaml.safe_load(TABLE.read_text("utf-8"))["readers"]
    bare = [
        name
        for name, row in rows.items()
        if row["kind"] == "exit-code" and len(str(row.get("reason", ""))) < 20
    ]
    assert bare == []


def test_contract_terminal_event_is_the_read_topic() -> None:
    contract = yaml.safe_load((NODE_DIR / "contract.yaml").read_text("utf-8"))
    assert (
        contract["terminal_event"] == "onex.evt.omnimarket.morning-tick-verdict-read.v1"
    )
