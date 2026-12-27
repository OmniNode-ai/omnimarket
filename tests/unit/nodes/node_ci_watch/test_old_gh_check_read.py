# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerCiWatch reads checks with a gh that has no ``pr checks --json`` (OMN-28358).

The gh packaged by the runtime image's distribution rejects
``gh pr checks --json``, so every deployed run ended ``error`` before it could
look at a check. These tests put such a gh on PATH as a real executable and run
the handler against it.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_ci_watch.handlers.handler_ci_watch import (
    EnumCiTerminalStatus,
    HandlerCiWatch,
    ModelCiWatchCommand,
)

pytestmark = pytest.mark.unit

_FAKE_GH = """#!{python}
import sys
from pathlib import Path

args = sys.argv[1:]
if args[:2] == ["pr", "checks"] and "--json" in args:
    sys.stderr.write("unknown flag: --json\\n")
    sys.exit(1)
if args[:2] == ["pr", "view"]:
    sys.stdout.write(Path({payload!r}).read_text())
    sys.exit(0)
if args[:2] == ["run", "list"]:
    sys.stdout.write("[]")
    sys.exit(0)
sys.stderr.write("unexpected gh call: " + " ".join(args) + "\\n")
sys.exit(2)
"""


def _run_check(
    name: str,
    conclusion: str,
    *,
    status: str = "COMPLETED",
    workflow: str = "CI",
    started: str = "2026-01-01T00:00:00Z",
) -> dict[str, Any]:
    return {
        "__typename": "CheckRun",
        "name": name,
        "workflowName": workflow,
        "status": status,
        "conclusion": conclusion,
        "startedAt": started,
        "detailsUrl": f"https://example.invalid/{name}",
    }


def _status_context(context: str, state: str) -> dict[str, Any]:
    return {
        "__typename": "StatusContext",
        "context": context,
        "state": state,
        "startedAt": "2026-01-01T00:00:00Z",
        "targetUrl": f"https://example.invalid/{context}",
    }


def _install_old_gh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, payload: object
) -> None:
    payload_path = tmp_path / "rollup.json"
    payload_path.write_text(json.dumps(payload), encoding="utf-8")
    gh = tmp_path / "gh"
    gh.write_text(
        _FAKE_GH.format(python=sys.executable, payload=str(payload_path)),
        encoding="utf-8",
    )
    gh.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))


def _command(*, auto_fix: bool = True) -> ModelCiWatchCommand:
    return ModelCiWatchCommand(
        pr_number=42,
        repo="OmniNode-ai/omnimarket",
        correlation_id="corr-old-gh",
        auto_fix=auto_fix,
    )


def test_old_gh_failed_check_ends_failed_with_no_repair_sent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rollup = [_run_check("lint", "FAILURE"), _run_check("tests", "SUCCESS")]
    _install_old_gh(tmp_path, monkeypatch, {"statusCheckRollup": rollup})

    result = HandlerCiWatch().handle(_command())

    assert result.terminal_status == EnumCiTerminalStatus.FAILED
    assert [c.name for c in result.failed_checks] == ["lint"]
    assert result.failed_checks[0].conclusion == "failure"
    assert result.failed_checks[0].url == "https://example.invalid/lint"
    assert result.auto_fix_status.startswith("repair_not_sent")


def test_old_gh_rollup_states_are_classified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    failing = [
        _run_check("failure", "FAILURE"),
        _run_check("timed-out", "TIMED_OUT"),
        _run_check("action-required", "ACTION_REQUIRED"),
        _run_check("startup-failure", "STARTUP_FAILURE"),
        _run_check("cancelled", "CANCELLED"),
        _status_context("status-failure", "FAILURE"),
        _status_context("status-error", "ERROR"),
    ]
    not_failing = [
        _run_check("success", "SUCCESS"),
        _run_check("skipped", "SKIPPED"),
        _run_check("neutral", "NEUTRAL"),
        _run_check("running", "", status="IN_PROGRESS"),
        _status_context("status-success", "SUCCESS"),
        _status_context("status-pending", "PENDING"),
    ]
    _install_old_gh(tmp_path, monkeypatch, {"statusCheckRollup": failing + not_failing})

    result = HandlerCiWatch().handle(_command(auto_fix=False))

    expected = [e.get("name") or e.get("context") for e in failing]
    assert [c.name for c in result.failed_checks] == expected


def test_old_gh_superseded_run_of_a_check_is_dropped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    early, late = "2026-01-01T00:00:00Z", "2026-01-01T01:00:00Z"
    rollup = [
        _run_check("lint", "CANCELLED", started=early),
        _run_check("lint", "SUCCESS", started=late),
        _run_check("gate", "SUCCESS", started=early),
        _run_check("gate", "FAILURE", started=late),
        # The same job name in another workflow is another check.
        _run_check("lint", "FAILURE", workflow="Nightly", started=early),
    ]
    _install_old_gh(tmp_path, monkeypatch, {"statusCheckRollup": rollup})

    result = HandlerCiWatch().handle(_command(auto_fix=False))

    assert [c.name for c in result.failed_checks] == ["gate", "lint"]


@pytest.mark.parametrize(
    "payload",
    [{"statusCheckRollup": []}, {"statusCheckRollup": None}, {}, []],
    ids=["empty", "null", "missing", "not-an-object"],
)
def test_old_gh_unreadable_rollup_is_error_never_passed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, payload: object
) -> None:
    _install_old_gh(tmp_path, monkeypatch, payload)

    result = HandlerCiWatch().handle(_command())

    assert result.terminal_status == EnumCiTerminalStatus.ERROR
    assert result.failed_checks == []
