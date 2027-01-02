# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A code job publishes one event before its first model call and one when it ends (OMN-28279)."""

from __future__ import annotations

import json
import subprocess
import uuid
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.delegated_code_edit.loop_ports import (
    DelegatedCodeEditPorts,
    deployed_lane_delegate_flags,
)
from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.nodes.node_delegated_code_edit_orchestrator import (
    HandlerDelegatedCodeEditOrchestrator,
    LoopReceiptExistsError,
    ModelTurnReply,
)
from tests.nodes.node_delegated_code_edit_orchestrator.test_code_split_before_first_call import (
    BASE,
    hold_limit,
    interface,
    part,
)
from tests.nodes.node_delegated_code_edit_orchestrator.test_handler_delegated_code_edit_orchestrator import (
    FIX,
    FakePorts,
    _a,
    _reply,
    _request,
)

pytestmark = pytest.mark.unit

PLANNED = "onex.evt.omnimarket.code-job-planned.v1"
ENDED = "onex.evt.omnimarket.code-job-ended.v1"
TRACED = "onex.evt.omnimarket.code-job-traced.v1"
CONTRACT = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_delegated_code_edit_orchestrator/contract.yaml"
)


class Publisher:
    def __init__(self, log: list[str], refuse: tuple[str, ...] = ()) -> None:
        self.log = log
        self.refuse = refuse
        self.sent: list[tuple[str, dict[str, Any]]] = []

    def publish(self, topic: str, event: Any) -> None:
        self.log.append(topic)
        if topic in self.refuse:
            raise ConnectionError("broker down")
        self.sent.append((topic, event.model_dump(mode="json")))


class Ports(FakePorts):
    def __init__(self, *args: Any, log: list[str], **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.log = log

    def delegate(self, *args: Any, **kwargs: Any) -> ModelTurnReply:
        self.log.append("model_call")
        return super().delegate(*args, **kwargs)


def answer(n: int = 1) -> ModelTurnReply:
    reply = _reply(
        n,
        _a("write", file_path="src/m.py", content=FIX),
        _a("finish", summary="done"),
    )
    return reply.model_copy(update={"model": "served-model", "backend_id": "lab-a"})


def cut(n: int) -> ModelTurnReply:
    return ModelTurnReply(
        run_id="", ok=False, invalid_reason="ran past 900 s", cut_off=True
    )


def drive(
    turns: list[ModelTurnReply],
    *,
    check_passes: tuple[bool, ...] = (True,),
    split: bool = False,
    refuse: tuple[str, ...] = (),
    **request_fields: Any,
) -> tuple[Any, Ports, Publisher, Any]:
    log: list[str] = []
    files = {"src/m.py": BASE} if split else None
    ports = Ports(turns, files=files, check_passes=check_passes, log=log)
    publisher = Publisher(log, refuse)
    if split:
        request_fields["code_interface"] = interface("one", "two")
    request = _request(**request_fields)
    handler = HandlerDelegatedCodeEditOrchestrator(ports, events=publisher)
    with pytest.MonkeyPatch.context() as patch:
        hold_limit(patch, 1 if split else None)
        result = handler.run(request)
    return result, ports, publisher, request


def bodies(
    publisher: Publisher,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    assert [topic for topic, _ in publisher.sent] == [PLANNED, ENDED, TRACED]
    return publisher.sent[0][1], publisher.sent[1][1], publisher.sent[2][1]


def test_code_job_events_whole_job_announces_before_the_first_model_call() -> None:
    result, ports, publisher, request = drive([answer()])
    assert result.status == "accepted"
    assert ports.log == [PLANNED, "model_call", ENDED, TRACED]
    planned, ended, _ = bodies(publisher)
    assert (
        planned["correlation_id"] == ended["correlation_id"] == request.correlation_id
    )
    assert planned["limit_used"] == "unknown"
    assert planned["number_of_parts"] == 1
    assert planned["size_of_work"] is None
    assert ended["model_key"] == "served-model"
    assert ended["backend_id"] == "lab-a"
    assert ended["parent_tests"] == "passed"
    assert ended["end"] == "passed"
    assert ended["cut_off_calls"] == 0


def test_code_job_events_split_job_announces_before_the_first_part() -> None:
    result, ports, publisher, _ = drive([part(1, "one"), part(2, "two")], split=True)
    assert result.status == "accepted"
    assert ports.log == [PLANNED, "model_call", "model_call", ENDED, TRACED]
    planned, ended, _ = bodies(publisher)
    assert planned["number_of_parts"] == ended["number_of_parts"] == 2
    assert ended["limit_used"] == 1
    assert ended["functions_to_write"] == 2
    assert ended["size_of_work"] > 0
    assert ended["end"] == "passed"
    assert ended["parent_tests"] == "passed"


def test_code_job_events_carry_no_prompt_code_or_path() -> None:
    _, _, publisher, request = drive([part(1, "one"), part(2, "two")], split=True)
    text = str(publisher.sent)
    for secret in (
        request.task,
        request.workspace_root,
        "src/m.py",
        "def ",
        "Return the number",
    ):
        assert secret not in text


def test_code_job_events_a_host_with_no_setting_records_not_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "omnimarket.handlers.code_job_event_publisher."
        "code_job_event_publisher_from_environment",
        lambda: None,
    )
    ports = FakePorts([answer()], files={"src/m.py": BASE}, check_passes=(True,))
    request = _request()
    result = HandlerDelegatedCodeEditOrchestrator(ports).run(request)
    assert result.status == "accepted"
    assert ports.receipts[request.correlation_id]["code_job_events"] == {
        "planned": "not_configured",
        "ended": "not_configured",
        "traced": "not_configured",
    }


def test_code_job_events_a_wrong_answer_ends_failed() -> None:
    result, _, publisher, _ = drive([answer()], check_passes=(False,), max_turns=1)
    assert result.status == "budget_exhausted"
    _, ended, _ = bodies(publisher)
    assert ended["end"] == "failed"
    assert ended["parent_tests"] == "failed"
    assert ended["status"] == "budget_exhausted"


def test_code_job_events_redelivery_publishes_no_second_pair() -> None:
    _, ports, publisher, request = drive([answer()])
    handler = HandlerDelegatedCodeEditOrchestrator(ports, events=publisher)
    with pytest.raises(LoopReceiptExistsError):
        handler.run(request)
    assert len(publisher.sent) == 3


def test_code_job_events_a_job_whose_parent_tests_never_ran_is_not_passed() -> None:
    failed = ModelTurnReply(run_id="", ok=False, invalid_reason="boom")
    result, _, publisher, _ = drive([failed, failed])
    assert result.status == "delegate_failed"
    _, ended, _ = bodies(publisher)
    assert ended["status"] == "delegate_failed"
    assert ended["parent_tests"] == "not_run"
    assert ended["end"] == "failed"
    assert ended["cut_off_calls"] == 0


@pytest.mark.parametrize("refused", [PLANNED, ENDED, TRACED])
def test_code_job_events_a_failed_publish_keeps_the_result_and_is_recorded(
    refused: str,
) -> None:
    result, ports, publisher, request = drive([answer()], refuse=(refused,))
    assert result.status == "accepted"
    assert [topic for topic, _ in publisher.sent] == [
        topic for topic in (PLANNED, ENDED, TRACED) if topic != refused
    ]
    record = ports.receipts[request.correlation_id]["code_job_events"]
    role = {PLANNED: "planned", ENDED: "ended", TRACED: "traced"}[refused]
    assert record[role] == "failed: ConnectionError: broker down"


def test_code_job_events_topics_are_declared_by_the_contract() -> None:
    contract = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    for topic in (PLANNED, ENDED, TRACED):
        assert topic in contract["event_bus"]["publish_topics"]
        assert topic in contract["externally_consumed_topics"]


@pytest.mark.parametrize("split", [False, True])
def test_code_job_cut_off_ends_cut_off_and_never_passed_or_failed(split: bool) -> None:
    result, _, publisher, _ = drive([cut(1), cut(2)], split=split)
    assert result.status == "cut_off"
    assert result.terminal_failure_cause == "cut_off"
    assert result.resumable is True
    _, ended, _ = bodies(publisher)
    assert ended["end"] == "cut_off"
    assert ended["status"] == "cut_off"
    assert ended["parent_tests"] == "not_run"
    assert ended["cut_off_calls"] == 2


def test_code_job_cut_off_once_then_passing_tests_is_passed_and_counted() -> None:
    result, _, publisher, _ = drive([cut(1), answer(2)])
    assert result.status == "accepted"
    _, ended, _ = bodies(publisher)
    assert ended["end"] == "passed"
    assert ended["cut_off_calls"] == 1


def test_code_job_cut_off_is_typed_on_the_reply_of_a_timed_out_delegate(
    tmp_path: Path,
) -> None:
    def never_answers(argv: list[str]) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(argv, 1)

    ports = DelegatedCodeEditPorts(
        onex=tmp_path / "onex",
        state_root=tmp_path,
        delegate_flags=deployed_lane_delegate_flags("dev"),
        run_delegate=never_answers,
    )
    reply = ports.delegate(_request(), "prompt", {}, 1)
    assert reply.cut_off is True
    # The deployed-lane call and its in-process retry were both cut off.
    assert reply.retried is not None
    assert reply.retried.cut_off is True
    assert reply.retried.retried is None


def test_code_job_events_report_the_last_parent_tests_of_a_repaired_split_job() -> None:
    result, _, publisher, _ = drive(
        [part(1, "one"), part(2, "two"), answer(3)],
        split=True,
        check_passes=(False, True),
    )
    assert result.status == "accepted"
    _, ended, _ = bodies(publisher)
    assert ended["end"] == "passed"
    assert ended["parent_tests"] == "passed"


class Store:
    """The settings store, holding one record or none."""

    def __init__(self, document: dict[str, object] | None) -> None:
        self.document = document
        self.read: list[str] = []

    async def read_current(self, overlay_id: str) -> dict[str, object] | None:
        self.read.append(overlay_id)
        return None if self.document is None else {"document": self.document}


def test_code_job_events_publisher_is_named_by_the_settings_store() -> None:
    # Imported here: at the merge base the module is absent, and every other case
    # in this file must still fail there for its own reason.
    from omnimarket.handlers.code_job_event_publisher import (
        code_job_event_publisher_from_environment,
    )

    store = Store({"kafka_bootstrap": "broker.invalid:1", "publish_timeout_s": 2.0})
    assert code_job_event_publisher_from_environment({}, store=store) is not None
    assert store.read == ["node_delegated_code_edit_orchestrator_events"]
    assert code_job_event_publisher_from_environment({}, store=Store(None)) is None


def test_code_job_events_an_invalid_setting_raises_and_takes_no_default() -> None:
    from omnimarket.handlers.code_job_event_publisher import (
        code_job_event_publisher_from_environment,
    )

    store = Store({"kafka_bootstrap": "broker.invalid:1"})
    with pytest.raises(NodeOverlayError, match="publish_timeout_s"):
        code_job_event_publisher_from_environment({}, store=store)


def test_code_job_cut_off_is_typed_on_the_reply_the_serving_side_cut_off(
    tmp_path: Path,
) -> None:
    run_id = "0b6f0c3e-6b7b-4a52-9d55-3c1f9a1e7a10"

    def serving_side_timeout(argv: list[str]) -> subprocess.CompletedProcess[str]:
        run_dir = tmp_path / "runs" / run_id
        run_dir.mkdir(parents=True)
        (run_dir / "receipt.json").write_text(
            json.dumps({"run_id": run_id, "status": "timeout"}), encoding="utf-8"
        )
        envelope = {"skill_name": "delegate", "run_id": run_id, "status": "timeout"}
        return subprocess.CompletedProcess(argv, 1, json.dumps(envelope), "")

    ports = DelegatedCodeEditPorts(
        onex=tmp_path / "onex",
        state_root=tmp_path,
        run_delegate=serving_side_timeout,
    )
    reply = ports.delegate(_request(), "prompt", {}, 1)
    assert reply.run_id == run_id
    assert reply.ok is False
    assert reply.cut_off is True


TEXT_OF_A_CUT_RUN = json.dumps(
    {
        "actions": [
            {"tool": "write", "file_path": "src/m.py", "content": FIX},
            {"tool": "finish", "summary": "done"},
        ]
    }
)


def cut_run_with_text(tmp_path: Path, seen: list[list[str]]) -> DelegatedCodeEditPorts:
    """The real port over runs that passed their time limit and left text behind."""

    def runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        seen.append(argv)
        run_id = str(uuid.uuid4())
        run_dir = tmp_path / "runs" / run_id
        run_dir.mkdir(parents=True)
        metrics = {"input_tokens": 11, "output_tokens": 7}
        receipt = {
            "run_id": run_id,
            "status": "timeout",
            "model": "served-model",
            "receipt": {
                "result": {"terminal_payload": {"payload": {"metrics": metrics}}}
            },
        }
        (run_dir / "receipt.json").write_text(json.dumps(receipt), encoding="utf-8")
        (run_dir / "result.txt").write_text(TEXT_OF_A_CUT_RUN, encoding="utf-8")
        envelope = {"skill_name": "delegate", "run_id": run_id, "status": "timeout"}
        return subprocess.CompletedProcess(argv, 1, json.dumps(envelope), "")

    return DelegatedCodeEditPorts(
        onex=tmp_path / "onex",
        state_root=tmp_path,
        delegate_flags=deployed_lane_delegate_flags("dev"),
        run_delegate=runner,
    )


def test_code_job_cut_off_text_is_not_read_as_an_answer(tmp_path: Path) -> None:
    seen: list[list[str]] = []
    reply = cut_run_with_text(tmp_path, seen).delegate(_request(), "prompt", {}, 1)
    assert reply.cut_off is True
    assert reply.ok is False
    assert reply.actions == ()
    assert reply.raw_text == ""
    assert reply.run_id
    assert (reply.model, reply.tokens_in, reply.tokens_out) == ("served-model", 11, 7)
    assert "passed its time limit" in reply.invalid_reason
    assert len(seen) == 1


@pytest.mark.parametrize("split", [False, True])
def test_code_job_cut_off_text_is_neither_applied_nor_joined(
    tmp_path: Path, split: bool
) -> None:
    real = cut_run_with_text(tmp_path, [])

    class CutPorts(Ports):
        def delegate(self, *args: Any, **kwargs: Any) -> ModelTurnReply:
            self.log.append("model_call")
            return real.delegate(*args, **kwargs)

    log: list[str] = []
    files = {"src/m.py": BASE} if split else None
    ports = CutPorts([], files=files, check_passes=(True,), log=log)
    publisher = Publisher(log)
    fields = {"code_interface": interface("one", "two")} if split else {}
    with pytest.MonkeyPatch.context() as patch:
        hold_limit(patch, 1 if split else None)
        result = HandlerDelegatedCodeEditOrchestrator(ports, events=publisher).run(
            _request(**fields)
        )
    assert result.status == "cut_off"
    assert result.changed_paths == ()
    _, ended, _ = bodies(publisher)
    assert ended["end"] == "cut_off"
    assert ended["cut_off_calls"] == 2
    assert ended["parent_tests"] == "not_run"
    assert ended["model_key"] == "served-model"


class RealClaimPorts(Ports):
    """Fake ports whose once-only claim and receipt are the real port's."""

    def __init__(self, state_root: Path, log: list[str]) -> None:
        super().__init__(
            [answer()], files={"src/m.py": BASE}, check_passes=(True,), log=log
        )
        self.real = DelegatedCodeEditPorts(
            onex=state_root / "onex", state_root=state_root
        )
        self.redeliver: Any = None

    def claim_loop_receipt(self, loop_run_id: str, *, resume: bool = False) -> None:
        self.real.claim_loop_receipt(loop_run_id, resume=resume)

    def write_loop_receipt(self, loop_run_id: str, payload: dict[str, object]) -> None:
        self.real.write_loop_receipt(loop_run_id, payload)

    def delegate(self, *args: Any, **kwargs: Any) -> ModelTurnReply:
        # Once only, so a claim that lets it through cannot recurse.
        redeliver, self.redeliver = self.redeliver, None
        if redeliver is not None:
            redeliver()
        return super().delegate(*args, **kwargs)


@pytest.mark.parametrize("still_running", [False, True])
def test_code_job_events_redelivery_is_refused_by_the_real_claim(
    tmp_path: Path, still_running: bool
) -> None:
    log: list[str] = []
    ports = RealClaimPorts(tmp_path, log)
    publisher = Publisher(log)
    handler = HandlerDelegatedCodeEditOrchestrator(ports, events=publisher)
    request = _request()

    def second_delivery() -> None:
        with pytest.raises(LoopReceiptExistsError):
            handler.run(request)

    if still_running:
        ports.redeliver = second_delivery
    handler.run(request)
    if not still_running:
        second_delivery()
    assert [topic for topic, _ in publisher.sent] == [PLANNED, ENDED, TRACED]
