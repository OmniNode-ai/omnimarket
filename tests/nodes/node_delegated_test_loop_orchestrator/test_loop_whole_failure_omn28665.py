# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28665 — the loop asks the whole question under a bound it read once, records
why, and never writes a whole text where it used to write a short one."""

from __future__ import annotations

import errno
import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import pytest

from omnimarket.delegated_test_loop.loop_ports import DelegatedTestLoopPorts
from omnimarket.nodes.node_delegated_test_loop_orchestrator.handlers.handler_delegated_test_loop_orchestrator import (
    HandlerDelegatedTestLoopOrchestrator,
)
from omnimarket.nodes.node_delegated_test_loop_orchestrator.handlers.replay import (
    replay_loop_receipt,
)
from omnimarket.nodes.node_delegated_test_loop_orchestrator.models.model_delegated_test_loop import (
    ModelDelegatedTestLoopRequest,
    ModelDelegateReply,
    ModelRunDigest,
)
from omnimarket.nodes.node_delegated_test_loop_orchestrator.protocols.protocol_delegated_test_loop_ports import (
    ModelGateToolRun,
    ModelPrompt,
    ModelRunReceipt,
)
from omnimarket.nodes.node_job_log_filler_effect.handlers.adapter_red_facts import (
    ModelJobLogFillerOverlay,
    build_record,
)
from omnimarket.nodes.node_push_validation_effect.models.model_focused_test_run_receipt import (
    MAX_JUNIT_BYTES,
)

pytestmark = pytest.mark.unit

TEST_PATH = "tests/unit/test_dtl_generated_0f1e2d3c.py"
CORRELATION = "00000000-0000-0000-0000-000000028665"
WHOLE_END = "THE-END-OF-THE-WHOLE-MESSAGE"
MESSAGE = "assert " + "m" * 900 + WHOLE_END
JUNIT = (
    '<testsuites><testsuite tests="1" failures="1"><testcase classname="t" name="a">'
    f'<failure message="{MESSAGE}">E   assert\ntests/t.py:3: AssertionError</failure>'
    "</testcase></testsuite></testsuites>"
)
PASSING = (
    '<testsuites><testsuite tests="1"><testcase classname="t" name="a"/>'
    "</testsuite></testsuites>"
)
NEW_KEYS = (
    "whole_message",
    "whole_frames",
    "whole_findings",
    "whole_digest_text",
    "problem_count",
    "input_cut",
    "input_at_limit",
    "question_fallback",
)


class _Store:
    """A settings store holding one record, or one that does not answer."""

    def __init__(self, bound: int | None = None, *, broken: bool = False) -> None:
        self.bound = bound
        self.broken = broken
        self.reads = 0

    async def read_current(self, overlay_id: str) -> dict[str, object] | None:
        self.reads += 1
        if self.broken:
            raise OSError("no answer")
        if self.bound is None:
            return None
        return {"document": {"question_max_bytes": self.bound}}


class _Ports(DelegatedTestLoopPorts):
    """The real adapter with the lab host and the model scripted."""

    def __init__(
        self,
        state: Path,
        store: _Store,
        *,
        junits: tuple[str, ...] = (JUNIT, PASSING),
        junit_truncated: bool = False,
        gate_output: str = "",
    ) -> None:
        super().__init__(
            onex=Path("onex"),
            state_root=state,
            source_clone=state,
            test_path=TEST_PATH,
            run_focused=None,
            settings_store=store,
        )
        self.state = state
        self.junits = list(junits)
        self.junit_truncated = junit_truncated
        self.gate_output = gate_output
        self.prompts: list[ModelPrompt] = []
        self.runs = 0

    def read_target(self, repo: str, ref: str, path: str) -> str:
        return "def f():\n    return 1\n"

    def delegate(self, prompt: ModelPrompt, attempt: int) -> ModelDelegateReply:
        self.prompts.append(prompt)
        return ModelDelegateReply(
            run_id=f"r{attempt}",
            ok=True,
            test_source=f"def test_x():\n    pass  # {attempt}\n",
        )

    def run(
        self,
        request: ModelDelegatedTestLoopRequest,
        ref: str,
        ref_role: Literal["fixed", "prefix", "mutation"],
        attempt: int,
        test_source: str,
    ) -> ModelRunReceipt:
        self.runs += 1
        junit = self.junits.pop(0) if ref_role == "fixed" else JUNIT
        passed = junit == PASSING
        gates = (
            (
                ModelGateToolRun(
                    path=TEST_PATH,
                    gate="ruff_check",
                    exit_code=1,
                    output=self.gate_output,
                ),
                ModelGateToolRun(path=TEST_PATH, gate="ruff_format", exit_code=0),
                ModelGateToolRun(path=TEST_PATH, gate="mypy", exit_code=0),
            )
            if passed and self.gate_output
            else ()
        )
        return ModelRunReceipt(
            receipt_id=f"{ref_role}-a{attempt}-{self.runs}",
            status="completed",
            exit_code=0 if passed else 1,
            junit_xml=junit,
            junit_truncated=self.junit_truncated,
            gate_outputs=gates,
        )


def _request() -> ModelDelegatedTestLoopRequest:
    return ModelDelegatedTestLoopRequest(
        correlation_id=CORRELATION,
        repo="a/b",
        fixed_ref="1" * 40,
        prefix_ref="2" * 40,
        criterion="c",
        target_path="src/a/b.py",
        timeout_seconds=300,
        test_path=TEST_PATH,
    )


def _loop(ports: _Ports) -> dict[str, object]:
    HandlerDelegatedTestLoopOrchestrator(ports).run(_request())
    path = ports.state / "runs" / CORRELATION / "loop_receipt.json"
    payload: dict[str, object] = json.loads(path.read_text())
    return payload


def _forms(payload: dict[str, object]) -> list[tuple[object, object]]:
    steps = payload["steps"]
    assert isinstance(steps, list)
    return [(s["form"], s["reason"]) for s in steps if s["kind"] == "prompt_form"]


def test_whole_failure_beside_the_old_fields_to_the_repair_question(
    tmp_path: Path,
) -> None:
    ports = _Ports(tmp_path, _Store(10**6))
    payload = _loop(ports)
    assert WHOLE_END in ports.prompts[1].prompt
    assert _forms(payload) == [("whole", "fits")]
    request = payload["request"]
    assert isinstance(request, dict)
    assert request["question_max_bytes"] == 10**6


@pytest.mark.parametrize(
    ("store", "reason"),
    [(_Store(), "bound_unset"), (_Store(broken=True), "bound_unreadable")],
)
def test_whole_failure_beside_the_old_fields_only_with_a_readable_bound(
    tmp_path: Path, store: _Store, reason: str
) -> None:
    ports = _Ports(tmp_path, store)
    payload = _loop(ports)
    assert WHOLE_END not in ports.prompts[1].prompt
    assert _forms(payload) == [("today", reason)]
    request = payload["request"]
    assert isinstance(request, dict)
    assert "question_max_bytes" not in request


def test_whole_failure_beside_the_old_fields_receipt_replays_and_holds_no_whole_key(
    tmp_path: Path,
) -> None:
    ports = _Ports(
        tmp_path,
        _Store(10**6),
        junits=(JUNIT, PASSING, PASSING),
        gate_output=f"{TEST_PATH}:1:1: F401 " + "g" * 900,
    )
    payload = _loop(ports)
    text = json.dumps(payload)
    kinds = [s["kind"] for s in payload["steps"]]
    assert "gate" in kinds
    assert "gate_repair" in kinds
    assert "g" * 900 in ports.prompts[2].prompt
    for key in NEW_KEYS:
        assert f'"{key}"' not in text
    assert WHOLE_END not in text
    assert "g" * 301 not in text
    assert _forms(payload) == [("whole", "fits"), ("whole", "fits")]
    assert replay_loop_receipt(payload).value == payload["result"]["status"]


def test_whole_failure_beside_the_old_fields_of_an_old_receipt_shape() -> None:
    old = {
        "receipt_id": "x",
        "receipt_status": "completed",
        "outcome": "failed_call",
        "message": "m",
        "frames": "f",
    }
    assert ModelRunDigest.model_validate(old).model_dump(mode="json")["message"] == "m"


def test_whole_failure_beside_the_old_fields_under_the_bound_read_at_the_start(
    tmp_path: Path,
) -> None:
    other = JUNIT.replace('name="a"', 'name="b"')
    store = _Store(10**6)

    class Changing(_Ports):
        def delegate(self, prompt: ModelPrompt, attempt: int) -> ModelDelegateReply:
            store.bound = 1
            return super().delegate(prompt, attempt)

    ports = Changing(tmp_path, store, junits=(JUNIT, other, PASSING))
    payload = _loop(ports)
    assert _forms(payload) == [("whole", "fits"), ("whole", "fits")]
    assert store.reads == 1


def test_whole_failure_beside_the_old_fields_not_from_a_report_marked_as_cut(
    tmp_path: Path,
) -> None:
    ports = _Ports(tmp_path, _Store(10**6), junit_truncated=True)
    payload = _loop(ports)
    assert _forms(payload) == [("today", "input_cut")]
    assert WHOLE_END not in ports.prompts[1].prompt


@pytest.mark.parametrize(
    ("size", "truncated", "cut"),
    [
        (MAX_JUNIT_BYTES - 2, True, True),
        (MAX_JUNIT_BYTES, False, True),
        (MAX_JUNIT_BYTES - 1, False, False),
    ],
)
def test_whole_failure_beside_the_old_fields_flag_or_byte_limit(
    tmp_path: Path, size: int, truncated: bool, cut: bool
) -> None:
    pad = size - len(JUNIT.encode())
    junit = JUNIT + " " * pad
    ports = _Ports(tmp_path, _Store())
    digest = ports.digest(
        ModelRunReceipt(
            receipt_id="x",
            status="completed",
            exit_code=1,
            junit_xml=junit,
            junit_truncated=truncated,
        )
    )
    assert digest.input_cut is cut


def _delegate_ports(
    state: Path, outcomes: list[BaseException | subprocess.CompletedProcess[str]]
) -> tuple[DelegatedTestLoopPorts, list[list[str]]]:
    calls: list[list[str]] = []

    def run_delegate(argv: list[str]) -> subprocess.CompletedProcess[str]:
        calls.append(list(argv))
        outcome = outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    ports = DelegatedTestLoopPorts(
        onex=Path("onex"),
        state_root=state,
        source_clone=state,
        test_path=TEST_PATH,
        run_focused=None,
        run_delegate=run_delegate,
    )
    return ports, calls


def _whole_prompt() -> ModelPrompt:
    return ModelPrompt(
        prompt="whole question",
        response_contract={},
        question_form="whole",
        today_prompt="old question",
    )


def _exit(stderr: str) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], 1, "", stderr)


def _too_long() -> OSError:
    return OSError(errno.E2BIG, "Argument list too long")


def test_whole_failure_beside_the_old_fields_or_the_old_question_if_too_long(
    tmp_path: Path,
) -> None:
    ports, calls = _delegate_ports(tmp_path, [_too_long(), _exit("x")])
    reply = ports.delegate(_whole_prompt(), 2)
    assert [c[2] for c in calls] == ["whole question", "old question"]
    assert reply.question_fallback == "argument_too_long"


def test_whole_failure_beside_the_old_fields_records_the_too_long_fallback(
    tmp_path: Path,
) -> None:
    starts: list[str] = []

    class TooLong(_Ports):
        def delegate(self, prompt: ModelPrompt, attempt: int) -> ModelDelegateReply:
            reply = super().delegate(prompt, attempt)
            if attempt == 1:
                return reply
            starts.append(prompt.prompt)
            return reply.model_copy(update={"question_fallback": "argument_too_long"})

    payload = _loop(TooLong(tmp_path, _Store(10**6)))
    assert _forms(payload) == [("whole", "fits"), ("today", "argument_too_long")]
    assert len(starts) == 1


@pytest.mark.parametrize(
    ("outcomes", "raised", "calls_made"),
    [
        ([_too_long(), _too_long()], errno.E2BIG, 2),
        ([OSError(errno.ENOENT, "no such file")], errno.ENOENT, 1),
    ],
)
def test_whole_failure_beside_the_old_fields_and_no_other_start_failure(
    tmp_path: Path, outcomes: list[BaseException], raised: int, calls_made: int
) -> None:
    ports, calls = _delegate_ports(tmp_path, list(outcomes))
    with pytest.raises(OSError, match=r"\[Errno") as error:
        ports.delegate(_whole_prompt(), 2)
    assert error.value.errno == raised
    assert len(calls) == calls_made


def test_whole_failure_beside_the_old_fields_and_an_old_question_is_not_retried(
    tmp_path: Path,
) -> None:
    ports, calls = _delegate_ports(tmp_path, [_too_long()])
    with pytest.raises(OSError, match="too long"):
        ports.delegate(ModelPrompt(prompt="p", response_contract={}), 2)
    assert len(calls) == 1


def test_whole_failure_beside_the_old_fields_no_second_start_after_an_exit(
    tmp_path: Path,
) -> None:
    ports, calls = _delegate_ports(tmp_path, [_exit("Argument list too long")])
    reply = ports.delegate(_whole_prompt(), 2)
    assert len(calls) == 1
    assert reply.question_fallback == ""


def test_whole_failure_beside_the_old_fields_no_whole_text_in_the_red_facts_record() -> (
    None
):
    record = build_record(
        repo="a/b",
        pr_number=1,
        head_sha="1" * 40,
        job_name="tests",
        job_id=1,
        text=JUNIT,
        total_bytes=len(JUNIT),
        cache_path=None,
        overlay=ModelJobLogFillerOverlay.model_construct(
            red_facts_line_chars=10_000, red_facts_max_lines=10
        ),
        now=datetime(2026, 1, 1, tzinfo=UTC),
    )
    dumped = record.model_dump_json()
    assert "m" * 100 in dumped
    assert WHOLE_END not in dumped
