# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The order of one code job's measure, split, parts and join (OMN-28244).

``plan_code_job`` runs before the first model turn. ``run_code_parts`` asks for each part through the loop's own
delegate step, joins the answers, and asks a refused part once more; it writes nothing. Measure, split and join are
the pure functions of the complexity, split and recombine compute nodes.
"""

from __future__ import annotations

import ast
import re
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
            expected_answer_tokens=sum(sizes.get(name, 0) for name in unit.owned_names),
        )
        for unit in split.units
    ]
    if len(split.units) > request.max_turns:
        record.split.status = "not_run"
        record.split.reason = "more_parts_than_turns"
        return record, ()
    return record, split.units


def module_view(
    base: str,
    own_names: tuple[str, ...],
    task_text: str,
    max_chars: int,
) -> str:
    """The module text shown to one part, cut to ``max_chars`` when it is long."""
    if len(base) <= max_chars:
        return base
    try:
        tree = ast.parse(base)
    except SyntaxError:
        return base[:max_chars]
    lines = base.split("\n")

    def _start(node: ast.stmt, floor: int = 1) -> int:
        decorators: list[ast.expr] = getattr(node, "decorator_list", [])
        start = min([node.lineno, *(d.lineno for d in decorators)])
        while start - 1 >= floor and lines[start - 2].strip().startswith("#"):
            start -= 1
        return start

    # Each segment: (kind, name, text). kind: import / def / header / method / other.
    segments: list[tuple[str, str, str]] = []
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            start = _start(node)
            segments.append(
                ("header", node.name, "\n".join(lines[start - 1 : node.lineno]))
            )
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    s = _start(item, floor=node.lineno + 1)
                    segments.append(
                        (
                            "method",
                            f"{node.name}.{item.name}",
                            "\n".join(lines[s - 1 : item.end_lineno]),
                        )
                    )
                else:
                    s = _start(item, floor=node.lineno + 1)
                    segments.append(
                        ("other", "", "\n".join(lines[s - 1 : item.end_lineno]))
                    )
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            s = _start(node)
            segments.append(("import", "", "\n".join(lines[s - 1 : node.end_lineno])))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            s = _start(node)
            segments.append(
                ("def", node.name, "\n".join(lines[s - 1 : node.end_lineno]))
            )
        else:
            s = _start(node)
            segments.append(("other", "", "\n".join(lines[s - 1 : node.end_lineno])))
    if not segments:
        return base[:max_chars]

    def _is_def(seg: tuple[str, str, str]) -> bool:
        return seg[0] in ("def", "header", "method")

    def _own(seg: tuple[str, str, str]) -> bool:
        if not _is_def(seg):
            return False
        return seg[1] in own_names or seg[1].rsplit(".", 1)[-1] in own_names

    def _header_index(idx: int) -> int | None:
        # Index of the class header preceding a method segment.
        if segments[idx][0] != "method":
            return None
        for j in range(idx - 1, -1, -1):
            if segments[j][0] == "header":
                return j
            if segments[j][0] in ("def", "header"):
                return None
        return None

    def _with_header(chosen: set[int], idx: int) -> set[int]:
        out = set(chosen)
        out.add(idx)
        h = _header_index(idx)
        if h is not None:
            out.add(h)
        return out

    def _left_out_names(chosen: set[int]) -> list[str]:
        names: list[str] = []
        for i, seg in enumerate(segments):
            if i not in chosen and _is_def(seg) and seg[1] not in names:
                names.append(seg[1])
        return names

    def _render(chosen: set[int], names: list[str]) -> str:
        blocks: list[str] = []
        skipped = False
        for i, seg in enumerate(segments):
            if i in chosen:
                if skipped:
                    blocks.append("# ...")
                    skipped = False
                blocks.append(seg[2])
            else:
                skipped = True
        if skipped:
            blocks.append("# ...")
        text = "\n\n".join(blocks)
        if names:
            text += (
                "\n\n# NOT SHOWN (already in the module; do not redefine them): "
                + ", ".join(names)
            )
        return text

    def _fits(chosen: set[int]) -> bool:
        return len(_render(chosen, _left_out_names(chosen))) <= max_chars

    chosen: set[int] = set()
    for i, seg in enumerate(segments):
        if seg[0] == "import":
            chosen.add(i)
    own_indices = [i for i, seg in enumerate(segments) if _own(seg)]
    for i in own_indices:
        chosen = _with_header(chosen, i)
    # Step 3: definitions mentioned as a whole word in the task text.
    mentioned: list[int] = []
    for i, seg in enumerate(segments):
        if _is_def(seg) and i not in chosen:
            short = seg[1].rsplit(".", 1)[-1]
            if re.search(rf"\b{re.escape(short)}\b", task_text):
                mentioned.append(i)
    for i in mentioned:
        candidate = _with_header(chosen, i)
        if _fits(candidate):
            chosen = candidate
    # Step 4: the surroundings, one step further out each time. A side stops at the
    # first segment that does not fit, so what is shown around a name is unbroken.
    anchors = own_indices if own_indices else mentioned
    if anchors:
        sides = [(anchor, step) for anchor in anchors for step in (-1, 1)]
        dist = 0
        while sides:
            dist += 1
            for side in tuple(sides):
                idx = side[0] + side[1] * dist
                if not 0 <= idx < len(segments) or not _fits(_with_header(chosen, idx)):
                    sides.remove(side)
                else:
                    chosen = _with_header(chosen, idx)
    else:
        for i in range(len(segments) - 1, -1, -1):
            if i not in chosen:
                candidate = _with_header(chosen, i)
                if _fits(candidate):
                    chosen = candidate
    names = _left_out_names(chosen)
    result = _render(chosen, names)
    if len(result) > max_chars:
        # Imports and own definitions alone exceed the budget: keep them and
        # trim the NOT SHOWN list, earliest names first.
        while names and len(_render(chosen, names)) > max_chars:
            names.pop()
        result = _render(chosen, names)
    return result


def part_prompt(unit: ModelDelegationSplitUnit, base: str, feedback: str = "") -> str:
    """One part's prompt: its own task and the module it changes, nothing of its siblings."""
    view = module_view(base, unit.owned_names, unit.source, MAX_PART_BASE_CHARS)
    return (
        "You are writing one part of a change to a Python module. Reply with ONE JSON "
        "object and nothing else:\n"
        f'{{"actions": [{{"tool": "write", "file_path": "{unit.path}", '
        '"content": "<definitions>"}]}\n'
        "content holds ONLY the definitions you add or change: complete top-level "
        "functions, constants, classes and new import lines. For a method of a class "
        "write `class <Name>:` holding only your methods. No unchanged definitions, no "
        "ellipses, no explanation. The definitions are joined onto the module by name.\n"
        "content MUST define every one of these names: "
        f"{', '.join(unit.owned_names)}.\n"
        "A changed function is written out whole. An answer without one of these "
        "names is refused.\n"
        "\n"
        f"PART\n{unit.source}\n"
        + (f"\nYOUR PREVIOUS ANSWER WAS REFUSED\n{feedback}\n" if feedback else "")
        + f"\nTHE MODULE {unit.path} AS IT IS NOW\n"
        f"```python\n{view}```\n"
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
            if parts[unit.unit_id].first_called_at_ms is None:
                parts[unit.unit_id].first_called_at_ms = at_ms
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
