# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The order of one code job's measure, split, parts and join (OMN-28244).

``plan_code_job`` runs before the first model turn. ``run_code_parts`` asks for each part through the loop's own
delegate step, joins the answers, and asks a refused part once more; it writes nothing. Measure, split and join are
the pure functions of the complexity, split and recombine compute nodes.
"""

from __future__ import annotations

from collections.abc import Callable

from omnimarket.handlers.container.container_overlay_dependencies import (
    packaged_contract_value,
)
from omnimarket.models.model_code_job import (
    EnumCodeFit,
    EnumCodeLimitState,
    ModelCodeInterface,
    ModelCodeLimitReading,
    ModelCodeSource,
)
from omnimarket.models.model_delegation_split_recombine import (
    ModelDelegationRecombineRequest,
    ModelDelegationRecombineResult,
    ModelDelegationSplitRequest,
    ModelDelegationSplitSuccess,
    ModelDelegationSplitUnit,
    ModelDelegationUnitAnswer,
)
from omnimarket.nodes.node_delegated_code_edit_orchestrator.models.model_code_job_record import (
    ModelCodeJobJoin,
    ModelCodeJobPart,
    ModelCodeJobRecord,
    ModelCodeJobSplit,
)
from omnimarket.nodes.node_delegated_code_edit_orchestrator.models.model_delegated_code_edit import (
    EnumCodeEditTool,
    ModelDelegatedCodeEditRequest,
    ModelTurnReply,
)
from omnimarket.nodes.node_delegation_recombine_compute.handlers.code_join import (
    join_code,
)
from omnimarket.nodes.node_delegation_split_compute.handlers.code_split import (
    split_code,
)
from omnimarket.nodes.node_routing_complexity_compute.handlers.code_size import (
    measure_code_job,
    packaged_size_rule,
)

#: Characters of the module shown to one part.
MAX_PART_BASE_CHARS = int(
    packaged_contract_value(
        "omnimarket.nodes.node_delegated_code_edit_orchestrator",
        "code_job_bounds",
        "max_part_base_chars",
    )
)

#: One part's model call: the prompt in; the turn number, its time and the reply out.
AskPart = Callable[[str], tuple[int, int, ModelTurnReply]]


class CodePartFailedError(RuntimeError):
    """A part's ``onex delegate`` run gave no reply twice."""


def plan_code_job(
    request: ModelDelegatedCodeEditRequest,
    *,
    at_ms: int,
) -> tuple[ModelCodeJobRecord, tuple[ModelDelegationSplitUnit, ...]]:
    """Size the job and, when it is over its stored limit, split it. No model call."""
    interface = request.code_interface
    if interface is None:
        return (
            ModelCodeJobRecord(
                size_of_work=None,
                size_reason="no declared interface",
                limit=ModelCodeLimitReading(
                    state=EnumCodeLimitState.UNKNOWN, reason="size_not_measured"
                ),
                fit=EnumCodeFit.LIMIT_UNKNOWN,
                split=ModelCodeJobSplit(status="not_needed", planned_at_ms=at_ms),
            ),
            (),
        )
    measured = measure_code_job(interface, packaged_size_rule())
    record = ModelCodeJobRecord(
        size_of_work=measured.size_of_work,
        limit=measured.limit,
        fit=measured.fit,
        split=ModelCodeJobSplit(
            status="not_needed", reason=measured.fit.value, planned_at_ms=at_ms
        ),
    )
    limit = measured.limit.expected_answer_tokens
    if measured.fit is not EnumCodeFit.OVER or limit is None:
        return record, ()
    split = split_code(
        ModelDelegationSplitRequest(
            task_id=request.correlation_id,
            task_class="code_generation",
            size_band="large",
            code_interface=interface,
            name_sizes=measured.size_of_work.per_name,
            part_size_limit=limit,
        )
    )
    if not isinstance(split, ModelDelegationSplitSuccess):
        record.split.status, record.split.reason = "not_decomposable", split.reason
        return record, ()
    sizes = {
        size.name: size.expected_answer_tokens
        for size in measured.size_of_work.per_name
    }
    record.split.status, record.split.reason = "split", ""
    record.split.parts = [
        ModelCodeJobPart(
            unit_id=unit.unit_id,
            node_kind=unit.node_kind,
            path=unit.path,
            owned_names=unit.owned_names,
            expected_answer_tokens=sum(sizes[name] for name in unit.owned_names),
        )
        for unit in split.units
    ]
    if len(split.units) > request.max_turns:
        record.split.status = "not_run"
        record.split.reason = "more_parts_than_turns"
        return record, ()
    return record, split.units


def part_prompt(unit: ModelDelegationSplitUnit, base: str, feedback: str = "") -> str:
    """One part's prompt: its own task and the module it changes, nothing of its siblings."""
    return (
        "You are writing one part of a change to a Python module. Reply with ONE JSON "
        "object and nothing else:\n"
        f'{{"actions": [{{"tool": "write", "file_path": "{unit.path}", '
        '"content": "<definitions>"}]}\n'
        "content holds ONLY the definitions you add or change: complete top-level "
        "functions, constants, classes and new import lines. For a method of a class "
        "write `class <Name>:` holding only your methods. No unchanged definitions, no "
        "ellipses, no explanation. The definitions are joined onto the module by name.\n"
        "\n"
        f"PART\n{unit.source}\n"
        + (f"\nYOUR PREVIOUS ANSWER WAS REFUSED\n{feedback}\n" if feedback else "")
        + f"\nTHE MODULE {unit.path} AS IT IS NOW\n"
        f"```python\n{base[:MAX_PART_BASE_CHARS]}```\n"
    )


def _definitions(reply: ModelTurnReply) -> str:
    """The content of the reply's write actions; empty when it wrote none."""
    if not reply.ok:
        return ""
    return "\n\n".join(
        action.content
        for action in reply.actions
        if action.tool == EnumCodeEditTool.WRITE
    )


def _join(
    task_id: str,
    interface: ModelCodeInterface,
    answers: dict[str, ModelDelegationUnitAnswer],
    base: dict[str, str],
) -> ModelDelegationRecombineResult:
    """The answers joined into their modules, in part order."""
    ordered = sorted(answers.values(), key=lambda item: item.position)
    sources = tuple(
        ModelCodeSource(path=path, source=source) for path, source in base.items()
    )
    request = ModelDelegationRecombineRequest(
        task_id=task_id,
        task_class="code_generation",
        answers=tuple(ordered),
        declared_names=tuple(item.name for item in interface.names),
        base_sources=sources,
    )
    return join_code(request, ordered)


def run_code_parts(
    interface: ModelCodeInterface,
    task_id: str,
    units: tuple[ModelDelegationSplitUnit, ...],
    base: dict[str, str],
    record: ModelCodeJobRecord,
    ask: AskPart,
) -> ModelDelegationRecombineResult:
    """Ask for every part, join them, ask each refused part once more, join again."""
    parts = {part.unit_id: part for part in record.split.parts}

    def answer(
        unit: ModelDelegationSplitUnit, feedback: str = ""
    ) -> ModelDelegationUnitAnswer:
        prompt = part_prompt(unit, base[unit.path], feedback)
        for _ in range(2):
            turn, at_ms, reply = ask(prompt)
            parts[unit.unit_id].turn = turn
            parts[unit.unit_id].called_at_ms = at_ms
            if reply.ok or reply.raw_text:
                return ModelDelegationUnitAnswer(
                    unit_id=unit.unit_id,
                    position=unit.position,
                    answer=_definitions(reply),
                    owned_names=unit.owned_names,
                    path=unit.path,
                )
        raise CodePartFailedError(
            f"two delegate runs of part {unit.unit_id} gave no reply: "
            + reply.invalid_reason
        )

    answers = {unit.unit_id: answer(unit) for unit in units}
    joined = _join(task_id, interface, answers, base)
    if joined.status == "refused":
        record.join = ModelCodeJobJoin(
            status="refused",
            first_refusals=joined.refusals,
            refusals=joined.refusals,
        )
        for unit in units:
            refused = [r for r in joined.refusals if r.unit_id == unit.unit_id]
            if refused:
                answers[unit.unit_id] = answer(
                    unit,
                    "".join(f"- {r.reason}: {r.name or '(answer)'}\n" for r in refused),
                )
        joined = _join(task_id, interface, answers, base)
    record.join = ModelCodeJobJoin(
        status=joined.status,
        first_refusals=record.join.first_refusals,
        refusals=joined.refusals,
    )
    return joined


__all__ = [
    "AskPart",
    "CodePartFailedError",
    "part_prompt",
    "plan_code_job",
    "run_code_parts",
]
