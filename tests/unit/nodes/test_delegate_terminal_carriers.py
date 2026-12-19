# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ladder reads a delegate run's terminal from every carrier the CLI prints (OMN-27610).

``onex delegate --json`` prints one ``ModelSkillResult`` line, and where the run's
terminal sits in it depends on how the run ended (``run_receipt_mode``,
``cli_delegate._delegation_result``):

* a handler result exists (an in-process success): ``result`` IS the terminal;
* otherwise ``result`` is a ``ModelReceiptRuntimeSummary`` and the terminal is in
  ``result.terminal_payload``, as the dispatched event envelope with the terminal under
  ``payload`` or bare when the run was in process, or in ``result.handler_result``.

Every shape here is a recorded one (``tests/fixtures/delegate_receipts``), not a fake
written to suit the reader. The envelope's own top-level ``correlation_id`` is the
delegation id; ``ModelReceiptRuntimeSummary`` carries none.
"""

from __future__ import annotations

import copy
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from benchmarks.delegation_ladder import run_ladder as ladder
from benchmarks.delegation_ladder.models import ModelTaskBundle
from omnimarket.nodes.node_model_setup_effect.handlers.delegate_receipt import (
    delegate_terminal,
)

pytestmark = pytest.mark.unit

_FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "delegate_receipts"


def _recorded(name: str) -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads((_FIXTURES / name).read_text(encoding="utf-8"))
    loaded.pop("_source", None)
    return loaded


def _dispatched() -> dict[str, Any]:
    return _recorded("omnibase_infra_omn18569_dispatched_envelope_carrier_receipt.json")


def _in_process_success() -> dict[str, Any]:
    return _recorded("recorded_in_process_success_receipt.json")


def _in_process_failure() -> dict[str, Any]:
    return _recorded("omnibase_infra_omn18306_failed_no_accepted_attempt_receipt.json")


def _handler_result_only() -> dict[str, Any]:
    """The recorded dispatched run with its terminal in ``handler_result`` alone.

    ``cli_delegate`` reads ``terminal_payload`` first and ``handler_result`` second,
    so a summary whose first carrier is ``null`` carries the terminal in the second.
    """
    envelope = _dispatched()
    result = envelope["result"]
    result["handler_result"] = copy.deepcopy(result["terminal_payload"]["payload"])
    result["terminal_payload"] = None
    return envelope


# name -> (envelope, whether the run answered)
_CARRIERS = {
    "dispatched_envelope_in_terminal_payload": (_dispatched, True),
    "bare_terminal_in_terminal_payload": (_in_process_failure, False),
    "result_is_the_terminal": (_in_process_success, True),
    "terminal_in_handler_result": (_handler_result_only, True),
}


def _bundle() -> ModelTaskBundle:
    return ModelTaskBundle(
        task_id="R3b-unit",
        rung="R3b",
        title="Select",
        task_type="review",
        provenance="unit control",
        prompt="Name the workflow.",
        scorer="exact_match",
        scorer_config={"accepted": ["workflow"]},
    )


def _state_with_receipt(root: Path, envelope: dict[str, Any]) -> None:
    """The run folder the CLI writes: top-level ids and the envelope under ``receipt``."""
    run = root / "runs" / envelope["run_id"]
    run.mkdir(parents=True)
    (run / "receipt.json").write_text(
        json.dumps(
            {
                "run_id": envelope["run_id"],
                "correlation_id": envelope["correlation_id"],
                "receipt": envelope,
            }
        ),
        encoding="utf-8",
    )


@pytest.mark.parametrize("name", list(_CARRIERS))
def test_the_terminal_is_found_in_each_real_carrier(name: str) -> None:
    make, answered = _CARRIERS[name]
    envelope = make()
    terminal = delegate_terminal(envelope)
    assert terminal is not None
    assert terminal["correlation_id"] == envelope["correlation_id"]
    assert (terminal["status"] == "completed") is answered
    assert bool(terminal["response"]) is answered


def test_a_receipt_with_no_terminal_in_any_carrier_has_none() -> None:
    envelope = _dispatched()
    envelope["result"]["terminal_payload"] = None
    assert delegate_terminal(envelope) is None


@pytest.mark.parametrize("name", list(_CARRIERS))
def test_the_ladder_stdout_parse_reads_the_terminal_from_each_carrier(
    name: str, tmp_path: Path
) -> None:
    make, answered = _CARRIERS[name]
    envelope = make()
    _state_with_receipt(tmp_path, envelope)
    got = ladder.parse_onex_stdout(json.dumps(envelope) + "\n", tmp_path)
    assert got.get("failure_kind") != "no_terminal_payload"
    assert bool(got["response"]) is answered
    assert got["run_id"] == envelope["run_id"]


@pytest.mark.parametrize("name", list(_CARRIERS))
def test_the_deployed_receipt_reads_the_answer_and_the_envelope_correlation_id(
    name: str,
) -> None:
    make, answered = _CARRIERS[name]
    envelope = make()
    got = ladder.parse_deployed_receipt(envelope)
    assert bool(got.response) is answered
    assert got.delegation_id == envelope["correlation_id"]
    assert got.attempts, "the terminal's attempts are kept"


def test_an_in_process_run_on_the_local_path_keeps_its_answer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """``--in-process`` prints ``result`` as the terminal itself; the answer is scored."""
    monkeypatch.setenv("OMNI_HOME", str(tmp_path))
    envelope = _in_process_success()
    seen: list[list[str]] = []

    def fake_run(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        seen.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, json.dumps(envelope) + "\n", "")

    monkeypatch.setattr(ladder.subprocess, "run", fake_run)
    got = ladder.invoke_local(_bundle(), tmp_path / "onex", None, in_process=True)
    assert "in-process" in seen[0]
    assert got.response == "held value"
    assert got.delegation_id == envelope["correlation_id"]
    assert not got.refused
