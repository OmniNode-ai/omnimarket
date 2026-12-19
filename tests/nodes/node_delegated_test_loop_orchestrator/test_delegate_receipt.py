# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27608 -- the test loop finds its delegate run in the ``--json`` envelope.

``onex delegate`` without ``--json`` prints only the model's answer on stdout and
one summary line on stderr; the run id goes to ``runs/<id>/diagnostics.log`` and
nowhere a program reads. The fake delegate here answers differently with and
without ``--json``, in the shapes the CLI prints, so a loop that forgets the flag
reads nothing and a loop that trusts the wrong JSON line is caught.
"""

from __future__ import annotations

import json
import subprocess
import uuid
from collections.abc import Callable
from pathlib import Path

import pytest

from omnimarket.delegated_test_loop.loop_ports import (
    IN_PROCESS_DELEGATE_FLAGS,
    DelegatedTestLoopPorts,
    deployed_lane_delegate_flags,
)
from omnimarket.nodes.node_delegated_test_loop_orchestrator import ModelPrompt
from omnimarket.nodes.node_push_validation_effect import (
    ModelFocusedTestRunReceipt,
    ModelFocusedTestRunRequest,
)

pytestmark = pytest.mark.unit

_TEST_PATH = "tests/unit/test_widget.py"
_TEST_SOURCE = "def test_widget() -> None:\n    assert 1 == 1\n"
_CORRELATION = "7c0d5b52-1f3e-4a6b-9a52-0d3c9f1e8a11"
_ANSWER = (
    "```json\n"
    + json.dumps({"test_path": _TEST_PATH, "test_source": _TEST_SOURCE})
    + "\n```"
)
_PROMPT = ModelPrompt(prompt="write the test", response_contract={"type": "object"})

Runner = Callable[[list[str]], subprocess.CompletedProcess[str]]


#: What ``run_receipt_mode`` puts in ``skill_name`` on every normal run: the node's
#: own name (omnibase_infra ``cli/receipt_mode.py``, ``skill_name=node_name``).
_NODE_SKILL_NAME = "node_delegate_skill_orchestrator"


def _envelope(
    run_id: object,
    *,
    status: str = "success",
    exit_code: int = 0,
    skill_name: str = _NODE_SKILL_NAME,
) -> str:
    """The one line ``onex delegate --json`` prints on stdout, in the recorded shape."""
    return json.dumps(
        {
            "skill_name": skill_name,
            "node_name": _NODE_SKILL_NAME,
            "status": status,
            "correlation_id": _CORRELATION,
            "run_id": run_id,
            "exit_code": exit_code,
        }
    )


def _write_run(
    state_root: Path,
    run_id: str,
    *,
    answer: str = _ANSWER,
    receipt: dict[str, object] | None = None,
) -> None:
    """The files one run leaves under ``runs/<run id>/``."""
    run_dir = state_root / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "result.txt").write_text(answer)
    (run_dir / "diagnostics.log").write_text(f"run_id={run_id}\n")
    body: dict[str, object] = {
        "run_id": run_id,
        "correlation_id": _CORRELATION,
        "model": "qwen-test",
        "receipt_id": _CORRELATION,
        "status": "success",
        # The dispatched shape the CLI records: the terminal rides in an event
        # envelope under ``payload`` (omnibase_infra ``delegate_terminal_resolver``).
        "receipt": {
            **json.loads(_envelope(run_id)),
            "result": {
                "terminal_payload": {
                    "envelope_id": str(uuid.uuid4()),
                    "payload": {
                        "status": "completed",
                        "correlation_id": _CORRELATION,
                        "task_type": "test",
                        "metrics": {"input_tokens": 3000, "output_tokens": 426},
                    },
                }
            },
        },
    }
    body.update(receipt or {})
    (run_dir / "receipt.json").write_text(json.dumps(body))


def _fake_delegate(
    state_root: Path,
    calls: list[list[str]],
    *,
    envelope_run_id: Callable[[str], object] = lambda run_id: run_id,
    receipt: dict[str, object] | None = None,
    json_stdout: Callable[[str], str] | None = None,
    stderr: Callable[[str], str] | None = None,
    returncode: int = 0,
    write: bool = True,
) -> Runner:
    """A delegate whose output depends on whether ``--json`` is in the argv."""

    def run(argv: list[str]) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        run_id = str(uuid.uuid4())
        if write:
            _write_run(state_root, run_id, receipt=receipt)
        if "--json" not in argv:
            # The interactive default: the answer, then one summary line.
            return subprocess.CompletedProcess(
                argv,
                returncode,
                stdout=_ANSWER + "\n",
                stderr="delegate: success in 1.2s\n",
            )
        stdout = (
            json_stdout(run_id)
            if json_stdout is not None
            else _envelope(envelope_run_id(run_id)) + "\n"
        )
        artifacts = (
            f"delegate artifacts: {state_root}/runs/{run_id}/result.txt "
            f"{state_root}/runs/{run_id}/receipt.json "
            f"{state_root}/runs/{run_id}/run.json state_root={state_root}\n"
        )
        if stderr is not None:
            artifacts = stderr(run_id)
        return subprocess.CompletedProcess(
            argv, returncode, stdout=stdout, stderr=artifacts if returncode == 0 else ""
        )

    return run


def _ports(
    state_root: Path,
    runner: Runner,
    delegate_flags: tuple[str, ...] = IN_PROCESS_DELEGATE_FLAGS,
) -> DelegatedTestLoopPorts:
    def never(_request: ModelFocusedTestRunRequest) -> ModelFocusedTestRunReceipt:
        raise AssertionError("no focused run in a delegate test")

    return DelegatedTestLoopPorts(
        onex=Path("/bin/onex"),
        state_root=state_root,
        source_clone=state_root,
        test_path=_TEST_PATH,
        run_focused=never,
        delegate_flags=delegate_flags,
        run_delegate=runner,
    )


def test_every_delegate_argv_asks_for_json(tmp_path: Path) -> None:
    for flags in (IN_PROCESS_DELEGATE_FLAGS, deployed_lane_delegate_flags("dev")):
        calls: list[list[str]] = []
        runner = _fake_delegate(tmp_path, calls)
        _ports(tmp_path, runner, flags).delegate(_PROMPT, 1)
        assert "--json" in calls[0]
        assert calls[0][:2] == ["/bin/onex", "delegate"]


def test_delegate_receipt_success_reads_the_run_from_the_envelope(
    tmp_path: Path,
) -> None:
    calls: list[list[str]] = []
    reply = _ports(tmp_path, _fake_delegate(tmp_path, calls)).delegate(_PROMPT, 1)
    assert reply.ok, reply.invalid_reason
    assert reply.test_source == _TEST_SOURCE
    assert (reply.tokens_in, reply.tokens_out) == (3000, 426)
    assert reply.model == "qwen-test"
    assert (tmp_path / "runs" / reply.run_id / "receipt.json").is_file()


def test_the_fake_prints_nothing_findable_without_json(tmp_path: Path) -> None:
    """Positive control: the default form has no run id, so a caller that drops
    ``--json`` cannot find its run."""
    runner = _fake_delegate(tmp_path, [])
    result = runner(["onex", "delegate", "x"])
    assert "run_id" not in result.stdout
    assert "runs/" not in result.stderr


@pytest.mark.parametrize(
    "bad",
    [
        "",
        None,
        7,
        "not-a-uuid",
        "../escape",
        "7C0D5B52-1F3E-4A6B-9A52-0D3C9F1E8A11",
        str(uuid.uuid4()) + "/../x",
    ],
    ids=["empty", "null", "int", "word", "path", "uppercase", "suffix"],
)
def test_run_id_that_is_not_a_canonical_uuid_is_never_accepted(
    tmp_path: Path, bad: object
) -> None:
    escape = tmp_path / "escape"
    escape.mkdir()
    (escape / "result.txt").write_text(_ANSWER)
    (escape / "receipt.json").write_text(json.dumps({"run_id": "../escape"}))
    calls: list[list[str]] = []
    runner = _fake_delegate(tmp_path, calls, envelope_run_id=lambda _id: bad)
    reply = _ports(tmp_path, runner).delegate(_PROMPT, 1)
    assert not reply.ok
    assert reply.test_source == ""
    assert reply.run_id == ""
    assert "no verifiable run id" in reply.invalid_reason
    assert (reply.tokens_in, reply.tokens_out) == (0, 0)


def _run_ids(state_root: Path) -> set[str]:
    return {path.name for path in (state_root / "runs").iterdir()}


def test_run_id_from_the_model_answer_is_not_the_run(tmp_path: Path) -> None:
    """A JSON line the model wrote, with a run id, is not the envelope."""
    planted = str(uuid.uuid4())
    _write_run(tmp_path, planted)
    forged = json.dumps({"run_id": planted, "skill_name": "other"})
    runner = _fake_delegate(
        tmp_path,
        [],
        json_stdout=lambda _run_id: forged + "\nmodel prose\n",
        stderr=lambda _run_id: "",
    )
    reply = _ports(tmp_path, runner).delegate(_PROMPT, 1)
    assert not reply.ok
    assert reply.run_id == ""
    # With the CLI's own artifacts line present, the run is that line's, never
    # the id in the forged JSON line.
    before = _run_ids(tmp_path)
    named = _fake_delegate(
        tmp_path, [], json_stdout=lambda _run_id: forged + "\nmodel prose\n"
    )
    reply = _ports(tmp_path, named).delegate(_PROMPT, 1)
    started = _run_ids(tmp_path) - before
    assert len(started) == 1
    assert reply.ok, reply.invalid_reason
    assert reply.run_id == next(iter(started))
    assert reply.run_id != planted
    assert (reply.tokens_in, reply.tokens_out) == (3000, 426)


@pytest.mark.parametrize(
    "forged",
    [
        lambda planted: json.dumps({"run_id": planted}),
        lambda planted: json.dumps({"run_id": planted, "skill_name": "other"}),
        lambda planted: json.dumps({"run_id": planted, "skill_name": None}),
    ],
    ids=["no-skill-name", "other-skill-name", "null-skill-name"],
)
def test_run_id_of_a_last_line_that_is_not_a_delegate_receipt_is_never_the_run(
    tmp_path: Path, forged: Callable[[str], str]
) -> None:
    """The last line alone is a JSON object with a run id, and no delegate says it
    is its receipt: the planted run has a receipt and a result.txt, and still no
    run is taken."""
    planted = str(uuid.uuid4())
    _write_run(tmp_path, planted)
    runner = _fake_delegate(
        tmp_path,
        [],
        json_stdout=lambda _run_id: forged(planted) + "\n",
        stderr=lambda _run_id: "",
    )
    reply = _ports(tmp_path, runner).delegate(_PROMPT, 1)
    assert not reply.ok
    assert reply.run_id == ""
    assert reply.test_source == ""
    assert (reply.tokens_in, reply.tokens_out) == (0, 0)
    assert "no verifiable run id" in reply.invalid_reason


def test_run_id_is_read_from_the_last_line_not_an_earlier_json_line(
    tmp_path: Path,
) -> None:
    planted = str(uuid.uuid4())
    _write_run(tmp_path, planted)
    earlier = json.dumps({"skill_name": _NODE_SKILL_NAME, "run_id": planted})
    runner = _fake_delegate(
        tmp_path, [], json_stdout=lambda run_id: earlier + "\n" + _envelope(run_id)
    )
    reply = _ports(tmp_path, runner).delegate(_PROMPT, 1)
    assert reply.ok, reply.invalid_reason
    assert reply.run_id != planted


def test_the_newest_run_directory_is_never_guessed(tmp_path: Path) -> None:
    runner = _fake_delegate(
        tmp_path,
        [],
        json_stdout=lambda _run_id: "no envelope\n",
        stderr=lambda _run_id: "",
    )
    reply = _ports(tmp_path, runner).delegate(_PROMPT, 1)
    assert not reply.ok
    assert reply.run_id == ""
    assert reply.test_source == ""


def test_receipt_naming_another_run_is_refused(tmp_path: Path) -> None:
    other = str(uuid.uuid4())
    runner = _fake_delegate(tmp_path, [], receipt={"run_id": other})
    reply = _ports(tmp_path, runner).delegate(_PROMPT, 1)
    assert not reply.ok
    assert reply.test_source == ""
    assert (reply.tokens_in, reply.tokens_out) == (0, 0)
    assert f"names run {other!r}" in reply.invalid_reason


def test_receipt_naming_another_correlation_is_refused(tmp_path: Path) -> None:
    runner = _fake_delegate(tmp_path, [], receipt={"correlation_id": str(uuid.uuid4())})
    reply = _ports(tmp_path, runner).delegate(_PROMPT, 1)
    assert not reply.ok
    assert reply.test_source == ""
    assert "names correlation" in reply.invalid_reason


def test_a_missing_receipt_is_refused_not_skipped(tmp_path: Path) -> None:
    runner = _fake_delegate(tmp_path, [])

    def without_receipt(argv: list[str]) -> subprocess.CompletedProcess[str]:
        result = runner(argv)
        for path in (tmp_path / "runs").glob("*/receipt.json"):
            path.unlink()
        return result

    reply = _ports(tmp_path, without_receipt).delegate(_PROMPT, 1)
    assert not reply.ok
    assert reply.test_source == ""
    assert "missing or unreadable" in reply.invalid_reason


def test_a_failed_run_with_no_answer_reports_the_exit(tmp_path: Path) -> None:
    runner = _fake_delegate(
        tmp_path,
        [],
        returncode=1,
        json_stdout=lambda run_id: (
            _envelope(run_id, status="failed", exit_code=1) + "\n"
        ),
    )

    def no_answer(argv: list[str]) -> subprocess.CompletedProcess[str]:
        result = runner(argv)
        for path in (tmp_path / "runs").glob("*/result.txt"):
            path.unlink()
        return result

    reply = _ports(tmp_path, no_answer).delegate(_PROMPT, 1)
    assert not reply.ok
    assert "onex delegate exited 1" in reply.invalid_reason


@pytest.mark.parametrize(
    ("status", "exit_code", "returncode"),
    [
        ("failed", 1, 1),
        ("failed", 1, 0),
        ("error", 1, 1),
        ("success", 1, 0),
        ("success", 0, 1),
        ("partial", 0, 0),
    ],
    ids=[
        "failed-exit-1",
        "failed-envelope-only",
        "error-exit-1",
        "success-with-exit-code-1",
        "process-exit-1-only",
        "partial",
    ],
)
def test_a_run_that_did_not_succeed_is_not_an_answer_whatever_result_txt_holds(
    tmp_path: Path, status: str, exit_code: int, returncode: int
) -> None:
    """A failed run (a gate veto, an exhausted ladder) can leave a result.txt and a
    matching receipt: neither makes it an answer, and the reply says how it ended."""
    runner = _fake_delegate(
        tmp_path,
        [],
        returncode=returncode,
        json_stdout=lambda run_id: (
            _envelope(run_id, status=status, exit_code=exit_code) + "\n"
        ),
    )
    reply = _ports(tmp_path, runner).delegate(_PROMPT, 1)
    assert not reply.ok
    assert reply.test_source == ""
    assert f"onex delegate exited {returncode}" in reply.invalid_reason
    if (status, exit_code) != ("success", 0):
        assert f"status {status!r} and exit code {exit_code}" in reply.invalid_reason
    # The receipt is this run's own, so its tokens are still counted.
    assert (reply.tokens_in, reply.tokens_out) == (3000, 426)
    assert (tmp_path / "runs" / reply.run_id / "result.txt").read_text() == _ANSWER


def test_an_envelope_without_status_or_exit_code_is_not_a_success(
    tmp_path: Path,
) -> None:
    def bare(run_id: str) -> str:
        return json.dumps({"skill_name": _NODE_SKILL_NAME, "run_id": run_id}) + "\n"

    reply = _ports(tmp_path, _fake_delegate(tmp_path, [], json_stdout=bare)).delegate(
        _PROMPT, 1
    )
    assert not reply.ok
    assert reply.test_source == ""
    assert "status None and exit code None" in reply.invalid_reason


def test_an_argument_refusal_names_no_run(tmp_path: Path) -> None:
    """Exit 2: no envelope, only an artifacts line, here for another state root."""

    def refused(argv: list[str]) -> subprocess.CompletedProcess[str]:
        run_id = str(uuid.uuid4())
        return subprocess.CompletedProcess(
            argv,
            2,
            stdout="",
            stderr=(
                "delegate artifacts (REFUSED -- argument_parsing): "
                f"/elsewhere/runs/{run_id}/receipt.json state_root=/elsewhere\n"
            ),
        )

    reply = _ports(tmp_path, refused).delegate(_PROMPT, 1)
    assert not reply.ok
    assert reply.run_id == ""
    assert "onex delegate exited 2" in reply.invalid_reason


_FIXTURES = Path(__file__).parent / "fixtures"


def _recorded(name: str) -> dict[str, object]:
    """One receipt envelope as ``onex delegate --json`` recorded it.

    The two files are copies of omnibase_infra ``tests/fixtures/delegation``
    ``omn18569/dispatched_envelope_carrier_receipt.json`` (a dispatched run that
    succeeded) and ``omn18306/failed_no_accepted_attempt_receipt.json`` (an
    in-process run that failed), with local paths scrubbed. They are the shape the
    CLI really prints: ``skill_name`` is the node's name, not ``delegate``.
    """
    loaded = json.loads((_FIXTURES / name).read_text())
    assert isinstance(loaded, dict)
    return loaded


def _recorded_runner(
    state_root: Path, envelope: dict[str, object], *, returncode: int
) -> Runner:
    """A delegate that prints ``envelope`` and leaves the run files the CLI writes.

    ``receipt.json`` has the keys ``_write_local_run_files`` writes: the ids and the
    accepted rung's model at the top, the whole envelope under ``receipt``.
    """

    def run(argv: list[str]) -> subprocess.CompletedProcess[str]:
        run_id = str(envelope["run_id"])
        run_dir = state_root / "runs" / run_id
        run_dir.mkdir(parents=True)
        (run_dir / "result.txt").write_text(_ANSWER)
        (run_dir / "receipt.json").write_text(
            json.dumps(
                {
                    "receipt_id": envelope["correlation_id"],
                    "correlation_id": envelope["correlation_id"],
                    "run_id": run_id,
                    "model": "recorded-model",
                    "status": envelope["status"],
                    "receipt": envelope,
                }
            )
        )
        return subprocess.CompletedProcess(
            argv,
            returncode,
            stdout="progress line\n" + json.dumps(envelope) + "\n",
            stderr="",
        )

    return run


def test_recorded_dispatched_success_receipt_is_accepted(tmp_path: Path) -> None:
    """The envelope of a real successful run names the node, and the run is taken."""
    envelope = _recorded("omn18569_dispatched_success_receipt.json")
    assert envelope["skill_name"] == _NODE_SKILL_NAME
    runner = _recorded_runner(tmp_path, envelope, returncode=0)
    reply = _ports(tmp_path, runner).delegate(_PROMPT, 1)
    assert reply.ok, reply.invalid_reason
    assert reply.run_id == envelope["run_id"]
    assert reply.test_source == _TEST_SOURCE
    # The tokens are the recorded terminal's, three levels down the dispatched carrier.
    assert (reply.tokens_in, reply.tokens_out) == (51, 788)
    assert reply.model == "recorded-model"


def test_recorded_in_process_receipt_counts_tokens_from_the_bare_terminal(
    tmp_path: Path,
) -> None:
    """In-process runs record the terminal bare under ``terminal_payload``."""
    envelope = _recorded("omn18306_in_process_failed_receipt.json")
    result = envelope["result"]
    assert isinstance(result, dict)
    terminal = result["terminal_payload"]
    assert isinstance(terminal, dict)
    assert "payload" not in terminal
    # The recorded run spent nothing; give it the spend of a run that did.
    terminal["metrics"] = {
        **terminal["metrics"],
        "input_tokens": 120,
        "output_tokens": 45,
    }
    runner = _recorded_runner(tmp_path, envelope, returncode=1)
    reply = _ports(tmp_path, runner).delegate(_PROMPT, 1)
    assert not reply.ok
    assert reply.run_id == envelope["run_id"]
    assert "status 'failed' and exit code 1" in reply.invalid_reason
    assert (reply.tokens_in, reply.tokens_out) == (120, 45)


def test_envelope_with_the_timeout_skill_name_is_the_envelope(tmp_path: Path) -> None:
    """The hard-timeout envelope is the one that says ``delegate`` (cli_delegate.py)."""
    envelope = _recorded("omn18569_dispatched_success_receipt.json")
    envelope.update(skill_name="delegate", status="failed", exit_code=1)
    runner = _recorded_runner(tmp_path, envelope, returncode=1)
    reply = _ports(tmp_path, runner).delegate(_PROMPT, 1)
    assert not reply.ok
    assert reply.run_id == envelope["run_id"]
    assert "status 'failed' and exit code 1" in reply.invalid_reason


def test_envelope_with_another_skill_name_is_not_the_envelope(tmp_path: Path) -> None:
    envelope = _recorded("omn18569_dispatched_success_receipt.json")
    envelope["skill_name"] = "node_something_else"
    runner = _recorded_runner(tmp_path, envelope, returncode=0)
    reply = _ports(tmp_path, runner).delegate(_PROMPT, 1)
    assert not reply.ok
    assert reply.run_id == ""
    assert "no verifiable run id" in reply.invalid_reason


@pytest.mark.parametrize(
    ("level", "key", "value"),
    [
        ("header", "status", "failed"),
        ("header", "status", None),
        ("header", "status", "omit"),
        ("header", "exit_code", False),
        ("header", "exit_code", 1),
        ("header", "exit_code", 0.0),
        ("header", "terminal_recorded", False),
        ("header", "route_attributed", 0),
        ("header", "backend_pin_honoured", False),
        ("header", "model_choice_honoured", False),
        ("header", "route_attributed", False),
        ("envelope", "status", "failed"),
        ("envelope", "status", "omit"),
        ("envelope", "run_id", "omit"),
        ("envelope", "correlation_id", "omit"),
        ("envelope", "exit_code", "omit"),
        ("envelope", "exit_code", 1),
        ("envelope", "exit_code", False),
        ("envelope", "exit_code", 0.0),
        ("summary", "exit_code", 1),
        ("summary", "workflow_result", "failed"),
        ("terminal", "status", "failed"),
        ("terminal", "status", "omit"),
        ("terminal", "truncated", True),
    ],
)
def test_saved_failure_prevents_answer_with_usage(
    tmp_path: Path, level: str, key: str, value: object
) -> None:
    envelope = _recorded("omn18569_dispatched_success_receipt.json")
    runner = _recorded_runner(tmp_path, envelope, returncode=0)

    def contradict(argv: list[str]) -> subprocess.CompletedProcess[str]:
        result = runner(argv)
        path = tmp_path / "runs" / str(envelope["run_id"]) / "receipt.json"
        data = json.loads(path.read_text())
        summary = data["receipt"]["result"]
        block = {
            "header": data,
            "envelope": data["receipt"],
            "summary": summary,
            "terminal": summary["terminal_payload"]["payload"],
        }[level]
        if value == "omit":
            del block[key]
        else:
            block[key] = value
        path.write_text(json.dumps(data))
        return result

    reply = _ports(tmp_path, contradict).delegate(_PROMPT, 1)
    assert not reply.ok
    assert reply.test_source == ""
    assert (reply.tokens_in, reply.tokens_out) == (51, 788)


@pytest.mark.parametrize("receipt", [None, [], "missing", {}, 0])
def test_incomplete_receipt_cannot_authorize_result_txt(
    tmp_path: Path, receipt: object
) -> None:
    runner = _fake_delegate(tmp_path, [], receipt={"receipt": receipt})
    reply = _ports(tmp_path, runner).delegate(_PROMPT, 1)
    assert not reply.ok
    assert reply.test_source == ""


@pytest.mark.parametrize(
    ("level", "key"),
    [
        ("header", "receipt_id"),
        ("envelope", "run_id"),
        ("envelope", "correlation_id"),
        ("event", "correlation_id"),
        ("terminal", "correlation_id"),
    ],
)
def test_inner_identity_mismatch_does_not_charge_this_run(
    tmp_path: Path, level: str, key: str
) -> None:
    envelope = _recorded("omn18569_dispatched_success_receipt.json")
    runner = _recorded_runner(tmp_path, envelope, returncode=0)

    def mismatch(argv: list[str]) -> subprocess.CompletedProcess[str]:
        result = runner(argv)
        path = tmp_path / "runs" / str(envelope["run_id"]) / "receipt.json"
        data = json.loads(path.read_text())
        event = data["receipt"]["result"]["terminal_payload"]
        block = {
            "header": data,
            "envelope": data["receipt"],
            "event": event,
            "terminal": event["payload"],
        }[level]
        block[key] = str(uuid.uuid4())
        path.write_text(json.dumps(data))
        return result

    reply = _ports(tmp_path, mismatch).delegate(_PROMPT, 1)
    assert not reply.ok
    assert reply.test_source == ""
    assert (reply.tokens_in, reply.tokens_out) == (0, 0)


def test_float_exit_code_is_not_an_integer_success(tmp_path: Path) -> None:
    def malformed(run_id: str) -> str:
        return json.dumps({**json.loads(_envelope(run_id)), "exit_code": 0.0})

    runner = _fake_delegate(tmp_path, [], json_stdout=malformed)
    reply = _ports(tmp_path, runner).delegate(_PROMPT, 1)
    assert not reply.ok
    assert reply.test_source == ""
    assert (reply.tokens_in, reply.tokens_out) == (3000, 426)


@pytest.mark.parametrize("carrier", ["direct", "terminal_payload", "handler_result"])
def test_success_variants_with_matching_proof(tmp_path: Path, carrier: str) -> None:
    envelope = _recorded("omn18569_dispatched_success_receipt.json")
    summary = envelope["result"]
    assert isinstance(summary, dict)
    payload = summary["terminal_payload"]["payload"]
    if carrier == "direct":
        envelope["result"] = payload
    else:
        summary.pop("terminal_payload")
        summary[carrier] = payload
    reply = _ports(
        tmp_path, _recorded_runner(tmp_path, envelope, returncode=0)
    ).delegate(_PROMPT, 1)
    assert reply.ok
    assert (reply.tokens_in, reply.tokens_out) == (51, 788)


def test_recorded_failure_with_legacy_metering_retains_usage(tmp_path: Path) -> None:
    envelope = _recorded("omn18306_in_process_failed_receipt.json")
    summary = envelope["result"]
    assert isinstance(summary, dict)
    summary["terminal_payload"]["metrics"].update(input_tokens=101, output_tokens=36)
    runner = _recorded_runner(tmp_path, envelope, returncode=1)

    def partial(argv: list[str]) -> subprocess.CompletedProcess[str]:
        result = runner(argv)
        path = tmp_path / "runs" / str(envelope["run_id"]) / "receipt.json"
        body = json.loads(path.read_text())
        del body["receipt_id"]
        body["receipt"] = {"result": summary}
        path.write_text(json.dumps(body))
        return result

    reply = _ports(tmp_path, partial).delegate(_PROMPT, 1)
    assert not reply.ok
    assert (reply.tokens_in, reply.tokens_out) == (101, 36)


@pytest.mark.parametrize("foreign_payload", [False, True])
def test_both_carriers_must_name_this_run(
    tmp_path: Path, *, foreign_payload: bool
) -> None:
    envelope = _recorded("omn18569_dispatched_success_receipt.json")
    runner = _recorded_runner(tmp_path, envelope, returncode=0)

    def dual(argv: list[str]) -> subprocess.CompletedProcess[str]:
        result = runner(argv)
        path = tmp_path / "runs" / str(envelope["run_id"]) / "receipt.json"
        data = json.loads(path.read_text())
        summary = data["receipt"]["result"]
        event = summary["terminal_payload"]
        payload = dict(event["payload"])
        if foreign_payload:
            payload["correlation_id"] = str(uuid.uuid4())
        summary["handler_result"] = {**event, "payload": payload}
        path.write_text(json.dumps(data))
        return result

    reply = _ports(tmp_path, dual).delegate(_PROMPT, 1)
    assert reply.ok is not foreign_payload
    assert bool(reply.test_source) is not foreign_payload
    assert (reply.tokens_in, reply.tokens_out) == (
        (0, 0) if foreign_payload else (51, 788)
    )


def test_invalid_counts_cannot_subtract_usage_on_failure(tmp_path: Path) -> None:
    envelope = _recorded("omn18569_dispatched_success_receipt.json")
    summary = envelope["result"]
    assert isinstance(summary, dict)
    summary["terminal_payload"]["payload"]["metrics"]["input_tokens"] = -1
    runner = _recorded_runner(tmp_path, envelope, returncode=1)
    reply = _ports(tmp_path, runner).delegate(_PROMPT, 1)
    assert not reply.ok
    assert (reply.tokens_in, reply.tokens_out) == (0, 788)


@pytest.mark.parametrize(
    ("mutation", "usable"),
    [
        ("same", True),
        ("empty_flag", True),
        ("failed", False),
        ("named_veto", False),
        ("exit", False),
        ("invalid_exit", False),
        ("foreign_failure", False),
    ],
)
@pytest.mark.parametrize("wrapped", [True, False])
def test_saved_secondary_verdict(
    tmp_path: Path, mutation: str, *, usable: bool, wrapped: bool
) -> None:
    envelope = _recorded("omn18569_dispatched_success_receipt.json")
    runner = _recorded_runner(tmp_path, envelope, returncode=0)

    def dual(argv: list[str]) -> subprocess.CompletedProcess[str]:
        result = runner(argv)
        path = tmp_path / "runs" / str(envelope["run_id"]) / "receipt.json"
        data = json.loads(path.read_text())
        summary = data["receipt"]["result"]
        event = summary["terminal_payload"]
        payload = dict(event["payload"])
        if mutation in {"failed", "foreign_failure"}:
            payload["status"] = "failed"
        if mutation == "foreign_failure":
            payload["correlation_id"] = str(uuid.uuid4())
        if mutation == "exit":
            payload["exit_code"] = 1
        if mutation in {"named_veto", "empty_flag"}:
            payload.update(
                quality_gate_passed=False,
                attempts=[],
                attempts_count=1,
                required_quality_bar=None,
                score_vs_required_bar=None,
                quality_score=None,
            )
        if mutation == "named_veto":
            payload["quality_gates_failed"] = ["required"]
        secondary = {**event, "payload": payload} if wrapped else payload
        if mutation == "invalid_exit":
            secondary["exit_code"] = False
        summary["handler_result"] = secondary
        path.write_text(json.dumps(data))
        return result

    reply = _ports(tmp_path, dual).delegate(_PROMPT, 1)
    assert reply.ok is usable
    assert bool(reply.test_source) is usable
    assert (reply.tokens_in, reply.tokens_out) == (
        (0, 0) if mutation == "foreign_failure" else (51, 788)
    )
