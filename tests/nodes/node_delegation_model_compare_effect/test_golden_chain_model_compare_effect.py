# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The scheduled model comparison (OMN-27910): the same quality-set tasks, each pinned to every named backend once."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest
from pydantic import ValidationError

from omnimarket.nodes.node_delegation_model_compare_effect.handlers.runner_model_compare import (
    ModelCompareRunner,
    load_quality_set,
    parse_receipt,
    render_table,
)
from omnimarket.nodes.node_delegation_model_compare_effect.models import (
    ModelModelCompareRequest,
)
from omnimarket.nodes.node_delegation_model_compare_effect.runtime_model_compare import (
    main,
)

pytestmark = pytest.mark.unit

TEN_TASK_TYPES = {
    "code_generation",
    "complex_reasoning",
    "document",
    "planning",
    "reasoning",
    "refactor",
    "research",
    "review",
    "summarization",
    "test",
}

Answer = Callable[[str, str, int], tuple[int, str, str]]


def _receipt(
    *,
    backend: str,
    status: str = "completed",
    gate: bool | None = True,
    latency_ms: int = 4000,
    output_tokens: int = 200,
    run_id: str = "run-1",
) -> str:
    payload = {
        "status": status,
        "quality_gate_passed": gate,
        "attempts": [{"backend_id": backend}],
        "metrics": {"latency_ms": latency_ms, "output_tokens": output_tokens},
        "terminal_failure_reason": None,
    }
    doc = {"run_id": run_id, "result": {"terminal_payload": {"payload": payload}}}
    return "answer text\n" + json.dumps(doc) + "\n"


def _pinned(argv: Sequence[str]) -> str:
    return argv[list(argv).index("--backend-id") + 1]


def _task_type(argv: Sequence[str]) -> str:
    return argv[list(argv).index("--task-type") + 1]


class _Runner:
    """Answers every call from a function of (backend, task type, timeout); records the calls under a lock."""

    def __init__(self, answer: Answer) -> None:
        self._answer = answer
        self.calls: list[list[str]] = []
        self._lock = threading.Lock()

    def __call__(self, argv: Sequence[str], timeout: int) -> tuple[int, str, str]:
        with self._lock:
            self.calls.append(list(argv))
        return self._answer(_pinned(argv), _task_type(argv), timeout)


def _healthy(backend: str, _task_type: str, _timeout: int) -> tuple[int, str, str]:
    return 0, _receipt(backend=backend), ""


def test_the_packaged_quality_set_is_the_ten_task_classes_with_a_prompt_each() -> None:
    tasks = load_quality_set()
    assert {t.task_type for t in tasks} == TEN_TASK_TYPES
    assert len(tasks) == 10
    assert len({t.task_id for t in tasks}) == 10
    assert all(t.prompt.strip() for t in tasks)


def test_every_backend_gets_every_task_once_and_each_call_is_pinned() -> None:
    runner = _Runner(_healthy)
    result = ModelCompareRunner(runner).run(
        ModelModelCompareRequest(backend_ids=("local-a", "local-b")), load_quality_set()
    )
    assert len(runner.calls) == 20
    pairs = {(_pinned(c), _task_type(c)) for c in runner.calls}
    assert pairs == {(b, t) for b in ("local-a", "local-b") for t in TEN_TASK_TYPES}
    for call in runner.calls:
        assert call[:2] == ["onex", "delegate"]
        assert "--json" in call
        assert call[call.index("--lane") + 1] == "dev"
    assert [s.backend_id for s in result.summaries] == ["local-a", "local-b"]
    assert all(
        s.runs == 10 and s.accepted == 10 and s.rejected == 0 for s in result.summaries
    )
    assert result.ok


def test_a_backend_that_fails_the_gate_counts_rejected_and_does_not_fail_the_run() -> (
    None
):
    def answer(backend: str, task_type: str, _timeout: int) -> tuple[int, str, str]:
        if backend == "local-b" and task_type in {"code_generation", "test"}:
            return 1, _receipt(backend=backend, status="failed", gate=False), ""
        return 0, _receipt(backend=backend), ""

    result = ModelCompareRunner(_Runner(answer)).run(
        ModelModelCompareRequest(backend_ids=("local-a", "local-b")), load_quality_set()
    )
    by_backend = {s.backend_id: s for s in result.summaries}
    assert (by_backend["local-a"].accepted, by_backend["local-a"].rejected) == (10, 0)
    assert (by_backend["local-b"].accepted, by_backend["local-b"].rejected) == (8, 2)
    assert result.ok
    assert result.no_receipt == 0


def test_a_run_that_printed_no_receipt_is_named_and_fails_the_whole_run() -> None:
    def answer(backend: str, task_type: str, _timeout: int) -> tuple[int, str, str]:
        if backend == "local-down":
            return 1, "", "no live consumer for the topic"
        return 0, _receipt(backend=backend), ""

    result = ModelCompareRunner(_Runner(answer)).run(
        ModelModelCompareRequest(backend_ids=("local-a", "local-down")),
        load_quality_set(),
    )
    down = next(s for s in result.summaries if s.backend_id == "local-down")
    assert down.no_receipt == 10
    assert down.accepted == 0
    assert result.no_receipt == 10
    assert not result.ok
    first = next(r for r in result.runs if r.backend_id == "local-down")
    assert first.outcome == "no_receipt"
    assert "no live consumer" in first.detail


def test_an_answer_from_another_backend_is_not_the_pinned_backends_acceptance() -> None:
    def answer(_backend: str, _task_type: str, _timeout: int) -> tuple[int, str, str]:
        return 0, _receipt(backend="local-other"), ""

    result = ModelCompareRunner(_Runner(answer)).run(
        ModelModelCompareRequest(backend_ids=("local-a",)), load_quality_set()
    )
    summary = result.summaries[0]
    assert summary.accepted == 0
    assert summary.pin_not_honoured == 10
    assert all(r.outcome == "pin_not_honoured" for r in result.runs)


def test_a_task_subset_runs_only_those_tasks() -> None:
    runner = _Runner(_healthy)
    ModelCompareRunner(runner).run(
        ModelModelCompareRequest(backend_ids=("local-a",), task_ids=("review",)),
        load_quality_set(),
    )
    assert [_task_type(c) for c in runner.calls] == ["review"]


def test_an_unknown_task_id_is_refused_before_any_call() -> None:
    runner = _Runner(_healthy)
    with pytest.raises(ValueError, match="no-such-task"):
        ModelCompareRunner(runner).run(
            ModelModelCompareRequest(
                backend_ids=("local-a",), task_ids=("no-such-task",)
            ),
            load_quality_set(),
        )
    assert runner.calls == []


def test_the_receipt_is_the_last_json_line_and_reads_latency_and_tokens() -> None:
    run = parse_receipt(
        _receipt(backend="local-a", latency_ms=1234, output_tokens=77, run_id="r9"),
        "local-a",
    )
    assert run.outcome == "accepted"
    assert (run.latency_ms, run.output_tokens, run.run_id) == (1234, 77, "r9")
    assert parse_receipt("no braces here\n", "local-a").outcome == "no_receipt"
    assert parse_receipt('{"run_id": "r"}\n', "local-a").outcome == "no_receipt"


@pytest.mark.parametrize(
    "args",
    [
        ("--lane", "prod"),
        ("--lane=prod",),
        ("--bus", "kafka", "--lane", "dev", "--lane", "prod"),
        ("--bus", "kafka"),
    ],
)
def test_the_request_refuses_any_lane_but_dev_and_a_missing_lane(
    args: tuple[str, ...],
) -> None:
    with pytest.raises(ValidationError):
        ModelModelCompareRequest(backend_ids=("local-a",), transport_args=args)


def test_the_default_transport_is_the_deployed_dev_lane() -> None:
    request = ModelModelCompareRequest(backend_ids=("local-a",))
    assert request.transport_args == (
        "--bus",
        "kafka",
        "--lane",
        "dev",
        "--locus",
        "deployed-lane",
    )
    assert request.delegate_command == ("onex", "delegate")


def test_a_request_needs_at_least_one_backend_and_names_each_once() -> None:
    with pytest.raises(ValidationError):
        ModelModelCompareRequest(backend_ids=())
    with pytest.raises(ValidationError):
        ModelModelCompareRequest(backend_ids=("local-a", "local-a"))


def test_the_table_has_one_line_per_backend() -> None:
    result = ModelCompareRunner(_Runner(_healthy)).run(
        ModelModelCompareRequest(backend_ids=("local-a", "local-b")), load_quality_set()
    )
    lines = render_table(result).splitlines()
    assert lines[1].split() == [
        "backend_id",
        "runs",
        "accepted",
        "rejected",
        "pin_not_honoured",
        "no_receipt",
        "median_ms",
    ]
    assert lines[2].split()[:4] == ["local-a", "10", "10", "0"]
    assert lines[3].split()[:4] == ["local-b", "10", "10", "0"]


def test_the_command_runs_the_named_backends_and_exits_zero(
    capsys: pytest.CaptureFixture[str],
) -> None:
    runner = _Runner(_healthy)
    code = main(
        [
            "run",
            "--backend-id",
            "local-a",
            "--backend-id",
            "local-b",
            "--task-id",
            "review",
        ],
        runner=runner,
    )
    assert code == 0
    assert len(runner.calls) == 2
    assert "local-a" in capsys.readouterr().out


def test_the_command_exits_one_when_a_backend_printed_no_receipt() -> None:
    def answer(_backend: str, _task_type: str, _timeout: int) -> tuple[int, str, str]:
        return 1, "", "refused"

    runner = _Runner(answer)
    assert (
        main(["run", "--backend-id", "local-a", "--task-id", "review"], runner=runner)
        == 1
    )


def test_the_command_prints_the_typed_result_with_json(
    capsys: pytest.CaptureFixture[str],
) -> None:
    runner = _Runner(_healthy)
    assert (
        main(
            ["run", "--json", "--backend-id", "local-a", "--task-id", "review"],
            runner=runner,
        )
        == 0
    )
    doc = json.loads(capsys.readouterr().out)
    assert doc["ok"] is True
    assert doc["summaries"][0]["accepted"] == 1


def test_the_command_exits_two_without_a_backend_or_for_an_unknown_task(
    capsys: pytest.CaptureFixture[str],
) -> None:
    runner = _Runner(_healthy)
    assert main(["run"], runner=runner) == 2
    assert (
        main(["run", "--backend-id", "local-a", "--task-id", "nope"], runner=runner)
        == 2
    )
    assert runner.calls == []
    assert capsys.readouterr().err


def test_the_command_reads_the_backend_ids_from_a_filed_list(tmp_path: Path) -> None:
    listing = tmp_path / "backends"
    listing.write_text("# the lab models\nlocal-a\n\n  local-b  \n", encoding="utf-8")
    runner = _Runner(_healthy)
    code = main(
        [
            "run",
            "--backend-ids-file",
            str(listing),
            "--backend-id",
            "local-c",
            "--task-id",
            "review",
        ],
        runner=runner,
    )
    assert code == 0
    assert sorted(_pinned(c) for c in runner.calls) == ["local-a", "local-b", "local-c"]


def test_the_command_exits_two_for_a_missing_backends_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    runner = _Runner(_healthy)
    assert (
        main(["run", "--backend-ids-file", str(tmp_path / "absent")], runner=runner)
        == 2
    )
    assert runner.calls == []
    assert "absent" in capsys.readouterr().err
