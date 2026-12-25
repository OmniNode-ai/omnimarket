# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_ci_summary_registry_compute (OMN-23505): the runtime chain and the contract.

A JSON request on stdin goes through the runtime module to the handler and comes back
as JSON. Golden, parity and refusal cases over the handler are in
test_node_ci_summary_registry_compute.py.
"""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest
import yaml

import omnimarket.nodes.node_ci_summary_registry_compute as _node_pkg
from omnimarket.nodes.node_ci_summary_registry_compute.handlers.handler_ci_summary_registry import (
    HandlerCiSummaryRegistry,
)
from omnimarket.nodes.node_ci_summary_registry_compute.runtime_ci_summary_registry import (
    main,
)

pytestmark = pytest.mark.unit

CONTRACT = {
    "contract": "ci_summary_external_check_modes",
    "version": 1,
    "modes": {"advisory": ["neutral"], "blocking": []},
    "entry_fields": ["mode", "reason"],
}
GOOD = {
    "mode": "advisory",
    "reason": "the reviewer reports neutral as its normal outcome",
}


def _run_cli(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], stdin: str
) -> tuple[int, str]:
    monkeypatch.setattr("sys.stdin", io.StringIO(stdin))
    code = main([])
    return code, capsys.readouterr().out


def test_runtime_cli_resolves_a_request_from_stdin(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    request = {
        "sweep_exclusions": {},
        "check_modes_contract": CONTRACT,
        "check_modes_overlay": {"A": GOOD},
    }
    code, out = _run_cli(monkeypatch, capsys, json.dumps(request))
    assert code == 0
    assert json.loads(out) == {
        "exclusions": {},
        "check_modes": {"A": ["neutral"]},
        "mode_notes": {"A": "declared advisory"},
        "refusals": [],
    }


def test_runtime_cli_names_a_caller_reported_unreadable_file_and_still_exits_zero(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    request = {
        "sweep_exclusions": {},
        "check_modes_error": "ci_summary_external_check_modes.json: absent",
    }
    code, out = _run_cli(monkeypatch, capsys, json.dumps(request))
    written = json.loads(out)
    assert code == 0
    assert written["check_modes"] == {}
    assert written["refusals"][0].startswith(
        "check-modes: unreadable or malformed: ci_summary"
    )


def test_error_runtime_cli_refuses_a_stdin_that_is_not_a_request(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out = _run_cli(monkeypatch, capsys, "not json")
    assert code == 2
    assert out == ""


def test_contract_declares_a_compute_node_with_an_importable_handler() -> None:
    contract = yaml.safe_load(
        (Path(_node_pkg.__file__).parent / "contract.yaml").read_text(encoding="utf-8")
    )
    assert contract["node_type"] == "compute"
    assert (
        contract["runtime_dispatch"]["command_topic"]
        == "onex.cmd.omnimarket.ci-summary-registry-requested.v1"
    )
    assert contract["handler"]["class"] == HandlerCiSummaryRegistry.__name__


def test_contract_publishes_the_resolved_and_failed_terminal_events() -> None:
    contract = yaml.safe_load(
        (Path(_node_pkg.__file__).parent / "contract.yaml").read_text(encoding="utf-8")
    )
    terminal = contract["runtime_dispatch"]["terminal_events"]
    assert terminal["success"] == "onex.evt.omnimarket.ci-summary-registry-resolved.v1"
    assert terminal["failure"] == "onex.evt.omnimarket.ci-summary-registry-failed.v1"
    assert not contract["event_bus"].get("publish_topics")
