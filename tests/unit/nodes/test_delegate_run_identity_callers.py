# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Callers that pass ``--json`` read their run from the outer envelope only (OMN-27610).

Two omnimarket callers of ``onex delegate`` already ask for ``--json``: the model
setup test delegation and the delegation ladder. Both then built a path from
whatever run id they found and read the receipt there without asking whether it
was that run's receipt. These tests pin the contract the code-edit loop already
holds (OMN-27596):

- the id comes from the one typed envelope on the last stdout line, never from
  another JSON line or from the model's answer;
- it is a canonical UUID before it is joined into any path;
- the receipt it names carries the same ``run_id`` and ``correlation_id``;
- a missing or mismatched receipt ends the read, with no fallback to a second
  source.

The fake delegate prints what the real CLI prints: without ``--json`` only the
model's answer on stdout and one summary line on stderr, with ``--json`` one
typed ``ModelSkillResult`` line.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from benchmarks.delegation_ladder import run_ladder as ladder
from benchmarks.delegation_ladder.models import ModelTaskBundle
from omnimarket.nodes.node_model_setup_effect.handlers import handler_model_setup
from omnimarket.nodes.node_model_setup_effect.handlers.delegate_receipt import (
    delegate_envelope,
)

pytestmark = pytest.mark.unit

_ANSWER = "held value"


def _terminal() -> dict[str, Any]:
    """The dispatched carrier: the event envelope that delivered the terminal."""
    return {
        "envelope_id": "6d98083b-28f6-5848-8365-5ca1b8aa5fef",
        "payload": {
            "status": "completed",
            "response": _ANSWER,
            "quality_gate_passed": True,
            "attempts": [
                {
                    "backend_id": "local-coder",
                    "tier": "local",
                    "acceptance_decision": "accept",
                    "acceptance_reason": "quality_bar_met",
                }
            ],
            "metrics": {"input_tokens": 10, "output_tokens": 2, "latency_ms": 90},
        },
    }


def _envelope(run_id: object, correlation_id: object) -> str:
    """The typed receipt line ``onex delegate --json`` prints on stdout."""
    envelope: dict[str, Any] = {
        "skill_name": "node_delegate_skill_orchestrator",
        "status": "success",
        "exit_code": 0,
        "result_model": (
            "omnibase_infra.cli.model_receipt_runtime_summary.ModelReceiptRuntimeSummary"
        ),
        "result": {"workflow_result": "completed", "terminal_payload": _terminal()},
    }
    if run_id is not None:
        envelope["run_id"] = run_id
    if correlation_id is not None:
        envelope["correlation_id"] = correlation_id
    return json.dumps(envelope)


def _write_receipt(
    state_root: Path, run_id: str, *, named_run: str, named_correlation: str
) -> Path:
    path = state_root / "runs" / run_id / "receipt.json"
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps(
            {
                "run_id": named_run,
                "correlation_id": named_correlation,
                "status": "success",
                "backend_id": "local-coder",
                "endpoint": "local",
                "backend_pin_honoured": True,
            }
        )
    )
    return path


def fake_delegate(
    argv: list[str], *, run_id: str, correlation_id: str
) -> subprocess.CompletedProcess[str]:
    """The CLI's two shapes: the answer alone without ``--json``, the envelope with it."""
    if "--json" not in argv:
        return subprocess.CompletedProcess(
            argv, 0, f"{_ANSWER}\n", "delegate: completed in 1.2s\n"
        )
    return subprocess.CompletedProcess(
        argv, 0, _envelope(run_id, correlation_id) + "\n", ""
    )


# ---------------------------------------------------------------- model setup


@pytest.fixture
def state_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "state"
    root.mkdir()
    monkeypatch.setenv("ONEX_STATE_DIR", str(root))
    return root


def test_model_setup_json_pinned_run_prints_the_envelope_the_receipt_is_read_from(
    state_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id, correlation_id = str(uuid4()), str(uuid4())
    _write_receipt(
        state_root, run_id, named_run=run_id, named_correlation=correlation_id
    )
    seen: list[list[str]] = []

    def run(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        seen.append(argv)
        return fake_delegate(argv, run_id=run_id, correlation_id=correlation_id)

    monkeypatch.setattr(handler_model_setup.subprocess, "run", run)
    monkeypatch.setattr(handler_model_setup, "_onex_command", lambda: ["onex"])
    code, stdout, stderr = handler_model_setup.run_pinned_delegation("local-coder")
    assert code == 0
    assert all("--json" in argv for argv in seen)
    receipt = handler_model_setup._receipt(stderr, stdout)
    assert receipt["run_id"] == run_id
    assert receipt["backend_id"] == "local-coder"


def test_model_setup_json_argv_without_json_has_no_receipt_line(
    state_root: Path,
) -> None:
    # The fake's no-flag shape: the answer alone, so nothing names a run.
    plain = fake_delegate(["onex", "delegate"], run_id="x", correlation_id="y")
    assert handler_model_setup._receipt(plain.stderr, plain.stdout) == {}


def test_model_setup_receipt_is_the_run_the_envelope_named(state_root: Path) -> None:
    run_id, correlation_id = str(uuid4()), str(uuid4())
    _write_receipt(
        state_root, run_id, named_run=run_id, named_correlation=correlation_id
    )
    stdout = "log line\n" + _envelope(run_id, correlation_id) + "\n"
    assert handler_model_setup._receipt("", stdout)["run_id"] == run_id


@pytest.mark.parametrize(
    "bad_id",
    ["r-1", "ABCDEF12-0000-0000-0000-000000000000", "../../etc", "a/b", "None", ""],
)
def test_model_setup_run_id_that_is_not_a_uuid_reads_no_receipt(
    state_root: Path, bad_id: str
) -> None:
    correlation_id = str(uuid4())
    if "/" not in bad_id and bad_id:
        _write_receipt(
            state_root, bad_id, named_run=bad_id, named_correlation=correlation_id
        )
    stdout = _envelope(bad_id, correlation_id) + "\n"
    assert handler_model_setup._receipt("", stdout) == {}


def test_model_setup_missing_run_id_reads_no_receipt(state_root: Path) -> None:
    assert handler_model_setup._receipt("", _envelope(None, str(uuid4())) + "\n") == {}


def test_model_setup_receipt_naming_another_run_is_refused(state_root: Path) -> None:
    run_id, correlation_id = str(uuid4()), str(uuid4())
    _write_receipt(
        state_root, run_id, named_run=str(uuid4()), named_correlation=correlation_id
    )
    assert (
        handler_model_setup._receipt("", _envelope(run_id, correlation_id) + "\n") == {}
    )


def test_model_setup_receipt_naming_another_correlation_is_refused(
    state_root: Path,
) -> None:
    run_id = str(uuid4())
    _write_receipt(state_root, run_id, named_run=run_id, named_correlation=str(uuid4()))
    assert (
        handler_model_setup._receipt("", _envelope(run_id, str(uuid4())) + "\n") == {}
    )


def test_model_setup_missing_receipt_reads_nothing(state_root: Path) -> None:
    assert (
        handler_model_setup._receipt("", _envelope(str(uuid4()), str(uuid4())) + "\n")
        == {}
    )


def test_model_setup_run_id_on_a_later_json_line_is_not_the_envelope(
    state_root: Path,
) -> None:
    run_id, correlation_id = str(uuid4()), str(uuid4())
    other = str(uuid4())
    _write_receipt(state_root, other, named_run=other, named_correlation=other)
    stdout = (
        _envelope(run_id, correlation_id)
        + "\n"
        + json.dumps({"run_id": other, "correlation_id": other})
        + "\n"
    )
    assert handler_model_setup._receipt("", stdout) == {}


def test_model_setup_json_line_that_is_not_a_delegate_envelope_names_no_run(
    state_root: Path,
) -> None:
    run_id = str(uuid4())
    _write_receipt(state_root, run_id, named_run=run_id, named_correlation=run_id)
    stdout = json.dumps({"run_id": run_id, "correlation_id": run_id}) + "\n"
    assert handler_model_setup._receipt("", stdout) == {}


def test_model_setup_bad_envelope_never_falls_back_to_the_stderr_path(
    state_root: Path, tmp_path: Path
) -> None:
    stray = tmp_path / "other" / "receipt.json"
    stray.parent.mkdir()
    stray.write_text(json.dumps({"status": "success", "backend_id": "local-coder"}))
    stderr = f"delegate artifacts: {stray.parent}/result.txt {stray} {stray.parent}/run.json\n"
    stdout = _envelope("r-1", str(uuid4())) + "\n"
    assert handler_model_setup._receipt(stderr, stdout) == {}


# --------------------------------------------------------------------- ladder


def _bundle() -> ModelTaskBundle:
    return ModelTaskBundle(
        task_id="R3-unit",
        rung="R3",
        title="Read",
        task_type="reasoning",
        provenance="unit control",
        prompt="Return the held answer.",
        scorer="exact_match",
        scorer_config={"accepted": [_ANSWER]},
    )


def test_ladder_parse_reads_the_receipt_of_the_run_the_envelope_named(
    tmp_path: Path,
) -> None:
    run_id, correlation_id = str(uuid4()), str(uuid4())
    path = _write_receipt(
        tmp_path, run_id, named_run=run_id, named_correlation=correlation_id
    )
    got = ladder.parse_onex_stdout(
        "log\n" + _envelope(run_id, correlation_id) + "\n", tmp_path
    )
    assert "failure_kind" not in got
    assert got["receipt"] == str(path)
    assert got["response"] == _ANSWER


@pytest.mark.parametrize("bad_id", [None, "", "None", "r-1", "../../x", "a/b", 7])
def test_ladder_run_id_that_is_not_a_uuid_builds_no_path(
    tmp_path: Path, bad_id: object
) -> None:
    got = ladder.parse_onex_stdout(_envelope(bad_id, str(uuid4())) + "\n", tmp_path)
    assert got["failure_kind"] == "no_receipt"
    assert got["response"] == ""
    assert "receipt" not in got
    assert "None" not in json.dumps(got)


def test_ladder_receipt_naming_another_run_is_refused(tmp_path: Path) -> None:
    run_id, correlation_id = str(uuid4()), str(uuid4())
    _write_receipt(
        tmp_path, run_id, named_run=str(uuid4()), named_correlation=correlation_id
    )
    got = ladder.parse_onex_stdout(_envelope(run_id, correlation_id) + "\n", tmp_path)
    assert got["failure_kind"] == "no_receipt"
    assert got["response"] == ""
    assert "receipt" not in got


def test_ladder_receipt_naming_another_correlation_is_refused(tmp_path: Path) -> None:
    run_id = str(uuid4())
    _write_receipt(tmp_path, run_id, named_run=run_id, named_correlation=str(uuid4()))
    got = ladder.parse_onex_stdout(_envelope(run_id, str(uuid4())) + "\n", tmp_path)
    assert got["failure_kind"] == "no_receipt"


def test_ladder_missing_receipt_is_never_continued_past(tmp_path: Path) -> None:
    got = ladder.parse_onex_stdout(
        _envelope(str(uuid4()), str(uuid4())) + "\n", tmp_path
    )
    assert got["failure_kind"] == "no_receipt"
    assert got["response"] == ""


def test_ladder_run_id_on_a_json_line_after_the_envelope_is_ignored(
    tmp_path: Path,
) -> None:
    run_id, correlation_id = str(uuid4()), str(uuid4())
    _write_receipt(tmp_path, run_id, named_run=run_id, named_correlation=correlation_id)
    stdout = _envelope(run_id, correlation_id) + "\n" + json.dumps({"run_id": run_id})
    got = ladder.parse_onex_stdout(stdout, tmp_path)
    assert got["failure_kind"] == "no_receipt"


def test_ladder_stdout_receipt_is_the_last_line_envelope_only() -> None:
    envelope = _envelope(str(uuid4()), str(uuid4()))
    assert delegate_envelope("log\n" + envelope + "\n") is not None
    # A JSON object the model printed first is not the receipt.
    assert delegate_envelope('{"run_id": "x"}\n' + envelope + "\n") is not None
    assert delegate_envelope(envelope + '\n{"run_id": "x"}\n') is None
    assert delegate_envelope('{"run_id": "x"}\n') is None


@pytest.mark.parametrize(
    "name", ["other_node", "ticket_pipeline", "", None, 7, ["delegate"]]
)
def test_a_json_line_of_another_skill_is_not_the_envelope(name: object) -> None:
    envelope = json.loads(_envelope(str(uuid4()), str(uuid4())))
    envelope["skill_name"] = name
    assert delegate_envelope(json.dumps(envelope) + "\n") is None


def test_the_timeout_envelope_says_delegate_and_is_the_envelope() -> None:
    # ``_timeout_receipt`` in omnibase_infra's cli_delegate.py is the one envelope
    # whose skill_name is "delegate".
    envelope = json.loads(_envelope(str(uuid4()), str(uuid4())))
    envelope.update(skill_name="delegate", status="failed", exit_code=1)
    assert delegate_envelope(json.dumps(envelope) + "\n") == envelope


# ---------------------------------------------------- a recorded, real receipt

#: Copied unchanged from omnibase_infra
#: ``tests/fixtures/delegation/omn18569/dispatched_envelope_carrier_receipt.json``: the
#: exact object ``run_receipt_mode`` prints for a finished ``onex delegate`` run, whose
#: skill_name is the node's name, not ``delegate``.
_RECORDED = json.loads(
    (
        Path(__file__).resolve().parents[2]
        / "fixtures"
        / "delegate_receipts"
        / "omnibase_infra_omn18569_dispatched_envelope_carrier_receipt.json"
    ).read_text()
)


def _recorded_stdout() -> str:
    """What ``--json`` prints: ``receipt.model_dump_json()``, one compact line."""
    return json.dumps(_RECORDED, separators=(",", ":")) + "\n"


def _write_recorded_receipt(state_root: Path) -> Path:
    """``receipt.json`` as ``_write_local_run_files`` writes it: identity, route, envelope."""
    path = state_root / "runs" / _RECORDED["run_id"] / "receipt.json"
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps(
            {
                "receipt_id": _RECORDED["correlation_id"],
                "correlation_id": _RECORDED["correlation_id"],
                "run_id": _RECORDED["run_id"],
                "status": _RECORDED["status"],
                "backend_id": "local-coder",
                "receipt": _RECORDED,
            }
        )
    )
    return path


def test_the_recorded_envelope_names_the_node_not_delegate() -> None:
    assert _RECORDED["skill_name"] == "node_delegate_skill_orchestrator"


def test_model_setup_accepts_a_recorded_real_receipt(state_root: Path) -> None:
    _write_recorded_receipt(state_root)
    receipt = handler_model_setup._receipt("", _recorded_stdout())
    assert receipt["run_id"] == _RECORDED["run_id"]
    assert receipt["status"] == "success"
    assert receipt["backend_id"] == "local-coder"


def test_the_ladder_accepts_a_recorded_real_receipt(tmp_path: Path) -> None:
    path = _write_recorded_receipt(tmp_path)
    got = ladder.parse_onex_stdout(_recorded_stdout(), tmp_path)
    assert "failure_kind" not in got
    assert got["receipt"] == str(path)
    assert got["response"] == "2, 3, 5, 7, 11"
    assert (got["input_tokens"], got["output_tokens"]) == (51, 788)


def test_ladder_json_run_on_rung_passes_json_and_reads_the_verified_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id, correlation_id = str(uuid4()), str(uuid4())
    _write_receipt(
        tmp_path / "state",
        run_id,
        named_run=run_id,
        named_correlation=correlation_id,
    )
    seen: list[list[str]] = []

    def run(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        if "delegate" not in argv:  # the driver's own ``git rev-parse``
            return subprocess.CompletedProcess(argv, 0, "", "")
        seen.append(argv)
        return fake_delegate(argv, run_id=run_id, correlation_id=correlation_id)

    monkeypatch.setattr(ladder.subprocess, "run", run)
    record = ladder.run_on_rung(
        _bundle(),
        ladder.RUNGS["local-qwen3.8-27b"],
        work_dir=tmp_path / "work",
        transcript_dir=tmp_path / "transcripts",
        ticket="OMN-0",
        lane="unit",
        state_root=tmp_path / "state",
        onex=tmp_path / "onex",
        harness_script=tmp_path / "harness.py",
        bus_flags=(),
        timeout_s=3,
    )
    assert [a for a in seen if "--json" not in a] == []
    assert record["delivered"] is True
    assert record["backend_pin_honoured"] is True


def test_ladder_json_run_on_rung_with_a_foreign_receipt_is_no_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id, correlation_id = str(uuid4()), str(uuid4())
    _write_receipt(
        tmp_path / "state",
        run_id,
        named_run=str(uuid4()),
        named_correlation=correlation_id,
    )

    def run(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        if "delegate" not in argv:  # the driver's own ``git rev-parse``
            return subprocess.CompletedProcess(argv, 0, "", "")
        return fake_delegate(argv, run_id=run_id, correlation_id=correlation_id)

    monkeypatch.setattr(ladder.subprocess, "run", run)
    record = ladder.run_on_rung(
        _bundle(),
        ladder.RUNGS["local-qwen3.8-27b"],
        work_dir=tmp_path / "work",
        transcript_dir=tmp_path / "transcripts",
        ticket="OMN-0",
        lane="unit",
        state_root=tmp_path / "state",
        onex=tmp_path / "onex",
        harness_script=tmp_path / "harness.py",
        bus_flags=(),
        timeout_s=3,
    )
    assert record["delivered"] is False
    assert record["failure_kind"] == "no_receipt"
    assert record["backend_pin_honoured"] is None


def test_ladder_json_every_delegate_argv_the_driver_builds_carries_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OMNI_HOME", str(tmp_path))
    seen: list[list[str]] = []

    def run(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        seen.append(argv)
        return subprocess.CompletedProcess(argv, 1, "", "refused")

    monkeypatch.setattr(ladder.subprocess, "run", run)
    ladder.invoke_local(_bundle(), tmp_path / "onex", None)
    ladder.invoke_local(_bundle(), tmp_path / "onex", None, in_process=True)
    ladder.invoke_pinned(
        _bundle(),
        ladder.BACKENDS["local-coder"],
        onex=tmp_path / "onex",
        timeout_s=3,
        run=run,
    )
    for rung in ("local-qwen3.8-27b", "openrouter-nemotron-super"):
        seen.append(
            ladder.rung_command(
                ladder.RUNGS[rung],
                prompt_file=tmp_path / "p.txt",
                task_type="reasoning",
                ticket="OMN-0",
                lane="unit",
                state_root=tmp_path,
                onex=tmp_path / "onex",
                harness_script=tmp_path / "h.py",
            )
        )
    assert len(seen) == 5
    assert [a for a in seen if "--json" not in a] == []
