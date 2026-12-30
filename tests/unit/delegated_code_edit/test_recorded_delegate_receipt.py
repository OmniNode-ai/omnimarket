# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The delegated code-edit loop reads a recorded, real ``onex delegate --json`` receipt (OMN-27596).

The fixture is a receipt recorded by omnibase_infra, copied unchanged from that
repository's ``tests/fixtures/delegation/omn18569/dispatched_envelope_carrier_receipt.json``.
It is the exact object ``run_receipt_mode`` prints for a finished ``onex delegate``
run, and its ``skill_name`` is ``node_delegate_skill_orchestrator`` (``skill_name`` is
the node's name; only the hard-timeout envelope says ``delegate``). Earlier tests of
this loop printed a ``delegate`` envelope the real command never prints, so every real
success would have been refused while every test passed.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from omnimarket.delegated_code_edit.loop_ports import (
    DelegatedCodeEditPorts,
    deployed_lane_delegate_flags,
)
from omnimarket.nodes.node_delegated_code_edit_orchestrator import (
    DelegatePinViolationError,
    ModelDeclaredCheck,
    ModelDelegatedCodeEditRequest,
    ModelDelegatePin,
)
from omnimarket.nodes.node_delegated_code_edit_orchestrator.handlers.pin_receipt import (
    delegate_run,
    delegate_terminal,
    pin_violation,
)

pytestmark = pytest.mark.unit

_FIXTURE = (
    Path(__file__).resolve().parents[2]
    / "fixtures"
    / "delegated_code_edit"
    / "omnibase_infra_omn18569_dispatched_envelope_carrier_receipt.json"
)
_ANSWER = json.dumps({"actions": [{"tool": "view", "path": "src/m.py"}]})


def _recorded() -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads(_FIXTURE.read_text())
    return loaded


def _recorded_terminal(envelope: dict[str, Any]) -> dict[str, Any]:
    """The delegation terminal inside the recorded event envelope (dispatched shape)."""
    terminal: dict[str, Any] = envelope["result"]["terminal_payload"]["payload"]
    return terminal


def _recorded_attempt_backend() -> str:
    envelope = _recorded()
    return str(_recorded_terminal(envelope)["attempts"][0]["backend_id"])


def _write_receipt_file(state: Path, envelope: dict[str, object]) -> Path:
    """``receipt.json`` as ``_write_local_run_files`` writes it: identity, then the envelope."""
    run_id = str(envelope["run_id"])
    # The loop acts only on the graded response, so the recorded one is the answer.
    delegate_terminal(envelope["result"])["response"] = _ANSWER
    run_dir = state / "runs" / run_id
    run_dir.mkdir(parents=True)
    (run_dir / "result.txt").write_text(_ANSWER)
    (run_dir / "receipt.json").write_text(
        json.dumps(
            {
                "receipt_id": envelope["correlation_id"],
                "correlation_id": envelope["correlation_id"],
                "run_id": run_id,
                "backend_id": _recorded_attempt_backend(),
                "status": envelope["status"],
                "receipt": envelope,
            },
            indent=2,
            sort_keys=True,
        )
    )
    return run_dir


def _request(root: Path, envelope: dict[str, object]) -> ModelDelegatedCodeEditRequest:
    return ModelDelegatedCodeEditRequest.model_validate(
        {
            "correlation_id": str(envelope["correlation_id"]),
            "task": "list the files",
            "workspace_root": str(root),
            "writable_globs": ("src/*.py",),
            "checks": (
                ModelDeclaredCheck(
                    name="tests", argv=("true",), targets=("tests/test_m.py",)
                ),
            ),
            "max_turns": 1,
            "caller_lane": "lane-x",
            "ticket": "OMN-27596",
        }
    )


def _ports(
    state: Path, envelope: dict[str, object], pin: ModelDelegatePin | None = None
) -> DelegatedCodeEditPorts:
    return DelegatedCodeEditPorts(
        onex=Path("/bin/onex"),
        state_root=state,
        delegate_flags=deployed_lane_delegate_flags("dev"),
        run_delegate=lambda argv: subprocess.CompletedProcess(
            argv, 0, _stdout(envelope), ""
        ),
        pin=pin,
    )


def _stdout(envelope: dict[str, object]) -> str:
    """What ``--json`` prints: ``receipt.model_dump_json()``, one compact line."""
    return json.dumps(envelope, separators=(",", ":")) + "\n"


def test_the_recorded_envelope_names_the_node_not_delegate() -> None:
    assert _recorded()["skill_name"] == "node_delegate_skill_orchestrator"


def test_a_recorded_real_receipt_is_accepted(tmp_path: Path) -> None:
    envelope = _recorded()
    _write_receipt_file(tmp_path, envelope)
    verified = delegate_run(_stdout(envelope), "", tmp_path, Path.read_text)
    assert verified.problem == ""
    assert verified.run_id == envelope["run_id"]


def test_a_recorded_real_receipt_gives_its_turn_to_the_loop(tmp_path: Path) -> None:
    envelope = _recorded()
    _write_receipt_file(tmp_path / "state", envelope)
    ports = _ports(tmp_path / "state", envelope)
    request = _request(tmp_path, envelope)
    reply = ports.delegate(request, "PROMPT", {"type": "object"}, 1)
    assert reply.ok, reply.invalid_reason
    assert reply.run_id == envelope["run_id"]
    assert (reply.tokens_in, reply.tokens_out) == (51, 788)


def test_the_timeout_envelope_is_accepted(tmp_path: Path) -> None:
    # ``_timeout_receipt`` in omnibase_infra's cli_delegate.py is the one envelope
    # whose skill_name is "delegate"; it is FAILED, exit 1, and names its own ids.
    envelope = {**_recorded(), "skill_name": "delegate", "status": "failed"}
    envelope["exit_code"] = 1
    _write_receipt_file(tmp_path, envelope)
    verified = delegate_run(_stdout(envelope), "", tmp_path, Path.read_text)
    assert verified.problem == ""
    assert verified.run_id == envelope["run_id"]


@pytest.mark.parametrize(
    "name", ["other_node", "ticket_pipeline", "", None, 7, ["delegate"]]
)
def test_a_json_line_of_another_skill_is_not_the_envelope(
    tmp_path: Path, name: object
) -> None:
    envelope = {**_recorded(), "skill_name": name}
    _write_receipt_file(tmp_path, envelope)
    verified = delegate_run(_stdout(envelope), "", tmp_path, Path.read_text)
    assert verified.run_id == ""
    assert "no verifiable run id" in verified.problem


def test_the_pin_reads_the_attempts_of_a_recorded_receipt(tmp_path: Path) -> None:
    envelope = _recorded()
    run_dir = _write_receipt_file(tmp_path, envelope)
    served = ModelDelegatePin(
        backend_id=_recorded_attempt_backend(),
        host="model.example",
        endpoint_url="https://model.example",
    )
    assert (
        pin_violation(
            run_dir / "receipt.json", served, (run_dir / "receipt.json").read_text()
        )
        == ""
    )
    other = served.model_copy(update={"backend_id": "some-other-backend"})
    problem = pin_violation(
        run_dir / "receipt.json", other, (run_dir / "receipt.json").read_text()
    )
    assert "an attempt on backend" in problem


def test_a_pinned_turn_on_a_recorded_receipt_from_another_backend_is_refused(
    tmp_path: Path,
) -> None:
    envelope = _recorded()
    _write_receipt_file(tmp_path / "state", envelope)
    ports = _ports(
        tmp_path / "state",
        envelope,
        ModelDelegatePin(
            backend_id="some-other-backend",
            host="model.example",
            endpoint_url="https://model.example",
        ),
    )
    request = _request(tmp_path, envelope)
    with pytest.raises(DelegatePinViolationError, match="backend"):
        ports.delegate(request, "PROMPT", {"type": "object"}, 1)


def test_an_in_process_receipt_carries_the_terminal_bare(tmp_path: Path) -> None:
    # An in-process run records the terminal bare in result.terminal_payload (and in
    # result.handler_result), not under the event envelope's "payload"
    # (omnibase_infra ``_TERMINAL_CARRIER_FIELDS``). The recorded terminal is moved
    # there unchanged; the pin and the token count read it from there.
    envelope = _recorded()
    bare = _recorded_terminal(envelope)
    envelope = {
        **envelope,
        "result": {**envelope["result"], "terminal_payload": bare},
    }
    run_dir = _write_receipt_file(tmp_path / "state", envelope)
    other = ModelDelegatePin(
        backend_id="some-other-backend",
        host="model.example",
        endpoint_url="https://model.example",
    )
    assert "an attempt on backend" in pin_violation(
        run_dir / "receipt.json", other, (run_dir / "receipt.json").read_text()
    )
    reply = _ports(tmp_path / "state", envelope).delegate(
        _request(tmp_path, envelope), "PROMPT", {"type": "object"}, 1
    )
    assert reply.ok, reply.invalid_reason
    assert (reply.tokens_in, reply.tokens_out) == (51, 788)
