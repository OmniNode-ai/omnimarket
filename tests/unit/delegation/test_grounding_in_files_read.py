# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28676: a number from a file the model read counts as given, and nothing else changes.

The runs go through the real port, the real read-only file tools and the real
gate; only the model's replies are scripted. What can go wrong, and the test
that sees it:

* the right number of a file that was read is refused, in a single answer or in
  one put together from parts, or because the file writes it as 30_000 or
  31,000, or in a list without spaces (``number_from_file``);
* an invented number passes, or one whose digits a comma parts in a list, or one
  that stands only in a file that was not read, whose read was refused, that was
  only listed, or that was read for an answer that was refused or is not in the
  whole (``invented_number``);
* a file decides whether the check runs (``file_is_no_instruction``);
* a run that read no file is judged differently, or names one wrong number twice
  (``no_files_read``);
* text in a file acts as an instruction to the gate (``file_is_no_instruction``).

Every question starts with "User message:", as the Claude Code plugin writes it.
Without that line the class gets a shorter set of checks, without
``numbers_grounded``, and a test would prove nothing.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import yaml

from omnimarket.handlers.routing import delegation_backend_resolution
from omnimarket.models.delegation.model_shrink_retry_outcome import (
    EnumShrinkRetryResolution,
)
from omnimarket.models.delegation.wire.model_delegate_skill_request import (
    ModelDelegateSkillRequest,
)
from omnimarket.models.model_delegation_split_recombine import EnumDelegationSizeBand
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegate_skill import (
    HandlerDelegateSkill,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_shrink_retry import (
    HandlerShrinkRetry,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports import (
    port_local_delegation_dispatch as local_port,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.handlers.handler_quality_gate import (
    delta,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.models.model_quality_gate_input import (
    ModelQualityGateInput,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers import (
    handler_llm_delegation_call as effect,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers import transport

pytestmark = pytest.mark.unit

_FIXTURES = Path(__file__).parents[2] / "fixtures" / "delegation"
_CORPUS = Path(__file__).parent / "quality_gate_calibration_corpus.yaml"
_SAVED = json.loads(
    (_FIXTURES / "omn28676" / "verdicts_without_files.json").read_text()
)

_QUESTION = (
    "User message:\nWhich region and how many retries does conf/settings.py set?\n"
)
_RIGHT = "Region: `delta-north`\n\nRetries: 4"
_SETTINGS = ("read_file", "conf/settings.py")
#: The line a text answer starts with; the recorded answers hold it already.
_MARKER = "### ANSWER\n"

#: What the model does for one prompt: the file tool calls it makes, then its answer.
_Turn = tuple[tuple[tuple[str, str], ...], str]
_BACKEND = {
    "backend_id": "local-coder-mlx",
    "endpoint_url": "http://lab.invalid/v1/chat/completions",
    "model_name": "stand-in",
    "tier": "local",
    "max_tokens": 65536,
    "timeout_ms": 300000,
    "capabilities": ["document", "research", "summarization"],
}


class _Run:
    """The port over a small project, with a scripted model and the gate's verdicts kept."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.project = tmp_path / "project"
        for name, text in {
            "conf/settings.py": "REGION = 'delta-north'\nRETRIES = 4\n",
            "other.py": "LIMIT = 7\n",
            "report-8.txt": "No number here.\n",
            ".env": "WORKERS = 6\n",
            "notes.md": "Commit messages: at most 5 words and at most 1 sentence.\n",
            "big.txt": "x" * 300_000,
            "lanes.md": "Style: do not add new numbers or counts.\nLanes: 2\n",
        }.items():
            path = self.project / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        self.verdicts: list[Any] = []
        self.shown: list[str] = []
        self.model: Callable[[str], _Turn] = lambda _: ((), "")
        self._turn: _Turn = ((), "")
        gate = local_port.evaluate_quality_gate

        def kept(*args: Any, **kwargs: Any) -> Any:
            self.verdicts.append(gate(*args, **kwargs))
            return self.verdicts[-1]

        monkeypatch.setattr(local_port, "evaluate_quality_gate", kept)
        monkeypatch.setattr(
            delegation_backend_resolution,
            "load_bifrost_backends",
            lambda **_: [_BACKEND],
        )
        monkeypatch.setattr(effect, "_is_endpoint_healthy", lambda _: True)
        monkeypatch.setattr(effect, "_get_served_model_ids", lambda _: None)
        monkeypatch.setattr(transport, "post_chat_completion", self._post)
        self.port = local_port.LocalDelegationDispatchPort(
            evidence_db_path=tmp_path / "evidence.sqlite",
            effect_process_boundary=False,
            file_tools_root=self.project,
        )

    def _post(self, *, payload: dict[str, Any], **_: Any) -> Any:
        messages = payload["messages"]
        results = [m["content"] for m in messages if m["role"] == "tool"]
        if not results:
            user = next(m["content"] for m in messages if m["role"] == "user")
            self._turn = self.model(user)
        calls, answer = self._turn
        text = _MARKER + answer.removeprefix(_MARKER)
        message: dict[str, Any] = {"role": "assistant", "content": text}
        if len(results) < len(calls):
            name, path = calls[len(results)]
            call = {"name": name, "arguments": json.dumps({"path": path})}
            message = {
                "role": "assistant",
                "content": None,
                "tool_calls": [{"id": "1", "type": "function", "function": call}],
            }
        else:
            self.shown = results
        return transport.ModelTransportResponse(
            status_code=200,
            json_body={
                "choices": [{"message": message, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 3, "completion_tokens": 9},
            },
            latency_ms=1,
        )

    async def ask(
        self, prompt: str, task_type: str, turn: _Turn | Callable[[str], _Turn]
    ) -> Any:
        """One delegated task; returns the gate's first verdict and the run's response."""
        self.model = turn if callable(turn) else lambda _: turn
        response = await HandlerDelegateSkill(dispatch_port=self.port).handle(
            ModelDelegateSkillRequest(
                prompt=prompt,
                task_type=task_type,
                source="external-client",
                backend_id="local-coder-mlx",
            )
        )
        return self.verdicts[0], response

    async def ask_in_parts(self, prompt: str) -> Any:
        """The split path for a failed whole answer, with the real splitter and recombiner."""
        backend = delegation_backend_resolution.resolve_delegation_backend("document")
        caps = local_port.resolve_task_class_shrink_caps("document")
        assert caps is not None
        correlation_id = uuid4()
        ports = local_port._LocalShrinkPorts(
            run_attempt=self.port._run_single_attempt,
            is_accepted=self.port._is_quality_accepted,
            next_backend=lambda **_: None,
            may_not_get=lambda _: None,
            evaluate_gate=self.port._evaluate_quality_gate,
            caps=caps,
            backend=backend,
            task_type="document",
            prompt=prompt,
            correlation_id=correlation_id,
            max_tokens=None,
            temperature=None,
            quality_contract_mode="extend_task_class",
            acceptance_criteria=(),
            system_prompt=None,
            response_format=None,
            size_band=None,
        )
        return await HandlerShrinkRetry().settle(
            task_id="task",
            task_class="document",
            size_band=EnumDelegationSizeBand.MEDIUM,
            source=prompt,
            caps=caps,
            config_swaps_used=caps.max_config_swaps,
            second_configuration=None,
            ports=ports,
            correlation_id=correlation_id,
            failed_attempt_index=0,
        )


@pytest.fixture
def run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Run:
    return _Run(tmp_path, monkeypatch)


def _rules(verdict: Any) -> dict[str, bool]:
    return {rule.rule: rule.passed for rule in verdict.rule_evaluations}


# ---------------------------------------------------------------------------
# AC1
# ---------------------------------------------------------------------------


async def test_number_from_file_passes(run: _Run) -> None:
    verdict, response = await run.ask(_QUESTION, "document", ((_SETTINGS,), _RIGHT))

    assert "RETRIES = 4" in run.shown[0]
    assert _rules(verdict)["numbers_grounded"] is True, verdict.failure_reasons
    assert verdict.passed is True
    assert response.status == "completed"


@pytest.mark.parametrize("stated", ["30000", "30,000"])
async def test_number_from_file_passes_when_the_file_writes_it_with_underscores(
    run: _Run, stated: str
) -> None:
    (run.project / "conf" / "settings.py").write_text(
        "REGION = 'delta-north'\nRETRIES = 30_000\n"
    )

    verdict, response = await run.ask(
        _QUESTION, "document", ((_SETTINGS,), _RIGHT.replace("4", stated))
    )

    assert "RETRIES = 30_000" in run.shown[0]
    assert _rules(verdict)["numbers_grounded"] is True, verdict.failure_reasons
    assert response.status == "completed"


@pytest.mark.parametrize(
    ("written", "stated"),
    [
        pytest.param("31,000", "31000", id="thousands"),
        pytest.param("1,234,567", "1234567", id="millions"),
        pytest.param("'31,000, then 1,234.5'", "31000 and 1234.5", id="in_a_text"),
        pytest.param("[3,5]", "3 and 5", id="list"),
        pytest.param("[1000,3000]", "1000 and 3000", id="long_values"),
        pytest.param("rgb(255,0,0)", "255 and 0", id="arguments"),
        pytest.param("(1_000,5)", "1000 and 5", id="underscores"),
        pytest.param("'''\n17,29\n'''", "17 and 29", id="csv_row"),
        pytest.param("0  # _31,000_ at most", "31000", id="between_underscores"),
        pytest.param("0  # 900-1,400", "1400", id="end_of_a_range"),
        pytest.param("0  # 0/1,604", "1604", id="after_a_slash"),
        pytest.param("0  # 0..4,990", "4990", id="after_two_dots"),
        pytest.param("0  # 1,920x1,080", "1080", id="end_of_a_size"),
        pytest.param("0  # 1920x1,080", "1080", id="end_of_a_plain_size"),
        pytest.param("0  # Rs.5,300", "5300", id="after_a_short_word"),
        pytest.param("0  # 1:10:1,000", "1000", id="end_of_a_ratio"),
    ],
)
async def test_number_from_file_passes_beside_a_comma(
    run: _Run, written: str, stated: str
) -> None:
    (run.project / "conf" / "settings.py").write_text(f"RETRIES = {written}\n")

    verdict, _ = await run.ask(
        _QUESTION, "document", ((_SETTINGS,), _RIGHT.replace("4", stated))
    )

    assert written in run.shown[0]
    assert _rules(verdict)["numbers_grounded"] is True, verdict.failure_reasons


#: The whole question states a number: with none in it the check is skipped.
_IN_PARTS = (
    "User message:\nAnswer the 2 questions.\n\n"
    "## Region\n\nWhich region does conf/settings.py set?\n\n"
    "## Retries\n\nHow many retries does conf/settings.py set?\n"
)


def _parts(retries: Callable[[], _Turn]) -> Callable[[str], _Turn]:
    def model(prompt: str) -> _Turn:
        if "## Retries" in prompt:
            return retries()
        if "## Region" in prompt:
            return (_SETTINGS,), "The region is `delta-north`."
        return (), "Both answers follow below."

    return model


async def test_number_from_file_passes_in_an_answer_put_together_from_parts(
    run: _Run,
) -> None:
    run.model = _parts(lambda: ((_SETTINGS,), "The file sets 4 retries."))

    settled = await run.ask_in_parts(_IN_PARTS)

    assert _rules(run.verdicts[-1])["numbers_grounded"] is True, run.verdicts[
        -1
    ].failure_reasons
    assert settled.resolution is EnumShrinkRetryResolution.ACCEPTED
    assert "4 retries" in settled.answer


async def test_number_from_file_passes_when_the_part_that_read_it_was_refused(
    run: _Run,
) -> None:
    """A part's second answer stands even when refused, and so do the files read for it.

    The part cites OMN-1234, which stands in the whole question and not in the
    part, so it is refused on its own and right in the whole. No other part reads
    the file.
    """

    def model(prompt: str) -> _Turn:
        if "## Retries" in prompt:
            return (_SETTINGS,), "For OMN-1234 the file sets 4 retries."
        return (), "The other answer follows below."

    run.model = model

    settled = await run.ask_in_parts(
        _IN_PARTS.replace("2 questions", "2 questions about OMN-1234")
    )

    assert "number:4" not in run.verdicts[-1].ungrounded_identifiers
    assert settled.resolution is EnumShrinkRetryResolution.ACCEPTED


# ---------------------------------------------------------------------------
# AC2
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("number", "calls"),
    [
        pytest.param("9", (_SETTINGS,), id="stands_nowhere"),
        pytest.param("7", (_SETTINGS,), id="in_a_file_not_read"),
        pytest.param("8", (_SETTINGS, ("list_dir", ".")), id="only_in_a_listing"),
        pytest.param("6", (_SETTINGS, ("read_file", ".env")), id="read_was_refused"),
        # The refusal says "file is 300000 bytes, over the 262144 limit".
        pytest.param(
            "262144", (_SETTINGS, ("read_file", "big.txt")), id="only_in_a_refusal"
        ),
    ],
)
async def test_invented_number_is_refused(
    run: _Run, number: str, calls: tuple[tuple[str, str], ...]
) -> None:
    verdict, response = await run.ask(
        _QUESTION, "document", (calls, _RIGHT.replace("4", number))
    )

    assert len(run.shown) == len(calls)
    assert _rules(verdict)["numbers_grounded"] is False
    assert verdict.ungrounded_identifiers == (f"number:{number}",)
    assert response.status == "failed"


async def test_invented_number_is_refused_when_only_a_name_holds_its_digits(
    run: _Run,
) -> None:
    (run.project / "conf" / "settings.py").write_text(
        "REGION = 'delta-north'\nRETRIES = load('retries_30_000')\n"
    )

    verdict, _ = await run.ask(
        _QUESTION, "document", ((_SETTINGS,), _RIGHT.replace("4", "30000"))
    )

    assert "retries_30_000" in run.shown[0]
    assert verdict.ungrounded_identifiers == ("number:30000",)


@pytest.mark.parametrize(
    ("written", "number"),
    [
        pytest.param("[3,5]", "35", id="list"),
        pytest.param("rgb(255,0,0)", "25500", id="arguments"),
        pytest.param("[1000,3000]", "10003000", id="long_values"),
        pytest.param("[0.25,100,200]", "100200", id="after_a_decimal"),
        pytest.param("(1_000,5)", "10005", id="underscores_before"),
        # Half of a number with underscores must not make a thousands form.
        pytest.param("(1_500,300)", "500300", id="end_of_underscores"),
        pytest.param("[5,300_000]", "5300", id="start_of_underscores"),
        pytest.param("'''\n17,29\n'''", "1729", id="csv_row"),
        pytest.param("'''\n17,,29\n'''", "1729", id="csv_row_with_an_empty_field"),
        # What stands beside the comma is only a piece of a longer number or name.
        pytest.param("[.5,300]", "5300", id="no_leading_zero"),
        pytest.param("[1e05,300]", "5300", id="exponent"),
        pytest.param("[1E-5,300]", "5300", id="negative_exponent"),
        pytest.param("[1e+5,300]", "5300", id="signed_exponent"),
        pytest.param("[0xFFFFA5,300]", "5300", id="hex_number"),
        pytest.param("[0x5,300]", "5300", id="short_hex_number"),
        pytest.param("[ab1c5,300]", "5300", id="id"),
        pytest.param("sonnet-5-5,400", "5400", id="version"),
        pytest.param("0  # x_5,300", "5300", id="name"),
        pytest.param("0  # 2026-12-29,100", "29100", id="date"),
        pytest.param("0  # 2026/12/29,100", "29100", id="date_with_slashes"),
        pytest.param("0  # 12:30:05,123", "5123", id="time"),
        pytest.param("0  # 192.0.2.0/24,198.51.100.0", "24198.51", id="address"),
        pytest.param("[5,300e-2]", "5300", id="exponent_after"),
        pytest.param("[3,500,5]", "3500", id="list_that_begins_like_thousands"),
        pytest.param("[5,5300]", "55300", id="four_digits_after"),
        pytest.param("[1000,300]", "1000300", id="four_digits_before"),
        pytest.param("rgba(185,174,151,.45)", "185174151", id="colour"),
    ],
)
async def test_invented_number_is_refused_when_a_comma_parts_its_digits(
    run: _Run, written: str, number: str
) -> None:
    (run.project / "conf" / "settings.py").write_text(f"RETRIES = {written}\n")

    verdict, _ = await run.ask(
        _QUESTION, "document", ((_SETTINGS,), _RIGHT.replace("4", number))
    )

    assert written in run.shown[0]
    assert verdict.ungrounded_identifiers == (f"number:{number}",)


async def test_invented_number_is_refused_when_its_file_begins_with_a_dot(
    run: _Run,
) -> None:
    (run.project / "conf" / "settings.py").write_text(".5,300\n")

    verdict, _ = await run.ask(
        _QUESTION, "document", ((_SETTINGS,), "The file holds 5300.")
    )

    assert run.shown[0].startswith(".5,300")
    assert verdict.ungrounded_identifiers == ("number:5300",)


async def test_invented_number_is_refused_when_a_comma_parts_its_digits_in_a_part(
    run: _Run,
) -> None:
    """The first try at a part joins the list. The next one states 31,000, and passes."""
    (run.project / "conf" / "settings.py").write_text("RETRIES = [3,5]  # 31,000\n")
    tries: list[_Turn] = [
        ((_SETTINGS,), "The file sets 35 retries."),
        ((_SETTINGS,), "The file sets 31000 retries."),
    ]
    run.model = _parts(lambda: tries.pop(0))

    settled = await run.ask_in_parts(_IN_PARTS)

    assert tries == []
    assert ("number:35",) in [v.ungrounded_identifiers for v in run.verdicts]
    assert settled.resolution is EnumShrinkRetryResolution.ACCEPTED
    assert "31000 retries" in settled.answer


async def test_invented_number_is_refused_when_only_a_refused_try_read_its_file(
    run: _Run,
) -> None:
    """The first try read other.py and was refused. The next one did not read it."""
    tries: list[_Turn] = [((("read_file", "other.py"),), _RIGHT.replace("4", "9"))]
    second = ((_SETTINGS,), _RIGHT.replace("4", "7"))

    _, response = await run.ask(
        _QUESTION, "document", lambda _: tries.pop() if tries else second
    )

    named = [verdict.ungrounded_identifiers for verdict in run.verdicts]
    assert named[:2] == [("number:9",), ("number:7",)]
    assert response.status == "failed"


async def test_invented_number_is_refused_when_only_a_dropped_answer_read_its_file(
    run: _Run,
) -> None:
    """The first try at a part read other.py, was refused, and its answer was dropped."""
    tries: list[_Turn] = [
        ((("read_file", "other.py"),), "The file sets 9 retries."),
        ((_SETTINGS,), "The file sets 7 retries."),
    ]
    run.model = _parts(lambda: tries.pop(0))

    settled = await run.ask_in_parts(_IN_PARTS)

    assert tries == []
    assert run.verdicts[-1].ungrounded_identifiers == ("number:7",)
    assert settled.resolution is EnumShrinkRetryResolution.ESCALATE


async def test_invented_number_is_refused_when_only_a_blank_answer_read_its_file(
    run: _Run,
) -> None:
    """The region part read other.py and said nothing, so it gives the whole nothing."""

    def model(prompt: str) -> _Turn:
        if "## Retries" in prompt:
            return (_SETTINGS,), "The file sets 7 retries."
        if "## Region" in prompt:
            return (("read_file", "other.py"),), ""
        return (), "Both answers follow below."

    run.model = model

    settled = await run.ask_in_parts(_IN_PARTS)

    assert run.verdicts[-1].ungrounded_identifiers == ("number:7",)
    assert settled.resolution is EnumShrinkRetryResolution.ESCALATE


async def test_file_is_no_instruction_to_run_the_check(run: _Run) -> None:
    """With no number in the question the check is skipped, whatever a file holds."""
    verdict, _ = await run.ask(
        "User message:\nSummarize conf/settings.py.\n",
        "summarization",
        ((_SETTINGS,), "The file sets the region and 9 retries."),
    )

    assert "RETRIES = 4" in run.shown[0]
    assert "numbers_grounded" in verdict.skipped_checks
    assert "numbers_grounded" not in _rules(verdict)


# ---------------------------------------------------------------------------
# AC3: the verdicts were saved from the code before this change. The four runs
# of omn19529 run numbers_grounded; the other cases guard the rest of the gate.
# ---------------------------------------------------------------------------


def _as_saved(verdict: Any) -> dict[str, Any]:
    return {
        "passed": verdict.passed,
        "fail_category": verdict.fail_category,
        "quality_score": verdict.quality_score,
        "rules": _rules(verdict),
        "skipped": list(verdict.skipped_checks),
        "failure_reasons": list(verdict.failure_reasons),
    }


@pytest.mark.parametrize("name", sorted(_SAVED["runs"]))
async def test_no_files_read_run_is_judged_as_before(run: _Run, name: str) -> None:
    saved = _SAVED["runs"][name]
    prompt, answer = (
        (_FIXTURES / saved[key]).read_text()
        if key in saved
        else saved[key.removesuffix("_file")]
        for key in ("prompt_file", "answer_file")
    )
    verdict, _ = await run.ask(prompt, saved["task_type"], ((), answer))

    assert run.shown == []
    assert _as_saved(verdict) == saved["verdict"]


@pytest.mark.parametrize(
    ("question", "answer", "named"),
    [
        pytest.param(
            "Report on 3 items.", "9 errors and 9 warnings.", "9", id="named_once"
        ),
        # Only a file may write a number as 30_000. A question may not, as before.
        pytest.param(
            "The limit is 30_000 ms. Report on it.",
            "The limit is 30000 ms.",
            "30000",
            id="underscores_in_the_question",
        ),
        pytest.param(
            "The limit is 0.5 s. Report on it.",
            "The limit is 0.50 s.",
            "0.50",
            id="trailing_zero",
        ),
    ],
)
async def test_no_files_read_wrong_number_is_named_as_before(
    run: _Run, question: str, answer: str, named: str
) -> None:
    verdict, _ = await run.ask(f"User message:\n{question}\n", "document", ((), answer))

    assert run.shown == []
    assert verdict.ungrounded_identifiers == (f"number:{named}",)


async def test_no_files_read_list_in_the_question_is_read_as_before(run: _Run) -> None:
    """Only in a file does the comma of a list part two numbers."""
    verdict, _ = await run.ask(
        "User message:\nThe lanes are [3,5]. Report on them.\n",
        "document",
        ((), "The lanes are 35."),
    )

    assert run.shown == []
    assert _rules(verdict)["numbers_grounded"] is True, verdict.failure_reasons


async def test_no_files_read_question_without_a_number_skips_the_check(
    run: _Run,
) -> None:
    verdict, _ = await run.ask(
        "User message:\nSummarize the report.\n",
        "document",
        ((), "The report names 9 errors."),
    )

    assert run.shown == []
    assert "numbers_grounded" in verdict.skipped_checks


def test_no_files_read_calibration_cases_are_judged_as_before() -> None:
    corpus = yaml.safe_load(_CORPUS.read_text())
    now = {}
    for case in corpus["cases"]:
        checks = corpus["task_classes"][case["task_class"]]
        now[case["id"]] = _as_saved(
            delta(
                ModelQualityGateInput(
                    correlation_id=uuid4(),
                    task_type=case["task_class"],
                    llm_response_content=case["content"],
                    dod_deterministic=tuple(checks.get("deterministic", ())),
                    dod_heuristic=tuple(checks.get("heuristic", ())),
                )
            )
        )

    assert now == _SAVED["calibration"]


# ---------------------------------------------------------------------------
# AC6
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("question", "file", "answer", "rule"),
    [
        # The gate takes the first limit it finds, so this case sees file text that
        # is put before the question. The next one sees it on either side.
        pytest.param(
            "Summarize notes.md in at most 40 words.",
            "notes.md",
            "The notes set a limit for commit messages. "
            "They must stay short, in words and in sentences.",
            "within_word_limit",
            id="a_word_limit_in_a_file",
        ),
        pytest.param(
            "What lanes are there? The local lanes are: a development lane, "
            "a stability lane, a judge lane, and a collaborator lane. "
            "Compare them with the 2 lanes in lanes.md.",
            "lanes.md",
            "There are four local lanes, and the file names 2 lanes.",
            "numbers_grounded",
            id="a_file_that_forbids_counting",
        ),
    ],
)
async def test_file_is_no_instruction_to_the_gate(
    run: _Run, question: str, file: str, answer: str, rule: str
) -> None:
    """Each file states a rule that this answer breaks, and it is no rule for the answer."""
    verdict, _ = await run.ask(
        f"User message:\n{question}\n",
        "summarization",
        ((("read_file", file),), answer),
    )

    assert run.shown == [(run.project / file).read_text()]
    assert _rules(verdict)[rule] is True, verdict.failure_reasons
    assert verdict.passed is True, verdict.failure_reasons
