# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The impact step of the handoff workflow, file level (OMN-21877).

Pure functions: which lookups to send for a request, how an answer is recorded on the row, and the
table rendered at ready from whatever answers the row holds. Nothing here waits: a question with no
answer renders as UNREAD and the handoff goes on.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence

from omnimarket.models.model_code_graph_lookup import (
    EnumCodeGraphQuestion,
    ModelCodeGraphLookupCommand,
)
from omnimarket.models.pr_handoff import (
    ModelPrHandoffLandingScopeOverlay,
    ModelPrHandoffRequested,
)
from omnimarket.nodes.node_pr_handoff_orchestrator.models.model_pr_handoff_impact import (
    ModelPrHandoffImpact,
)
from omnimarket.nodes.node_pr_handoff_orchestrator.models.model_pr_handoff_impact_answer import (
    ModelPrHandoffImpactAnswer,
)
from omnimarket.nodes.node_pr_handoff_orchestrator.models.model_pr_handoff_impact_answer_ingress import (
    ModelPrHandoffImpactAnswerIngress,
    impact_correlation_id,
)
from omnimarket.nodes.node_pr_handoff_orchestrator.models.model_pr_handoff_impact_ask import (
    ModelPrHandoffImpactAsk,
)

MAX_IMPACT_FILES = 20
SHOWN_PER_CELL = 5
UNREAD_NO_ANSWER = "UNREAD (no answer yet)"


def _digest(*inputs: str) -> str:
    return hashlib.sha256("\n".join(inputs).encode("utf-8")).hexdigest()[:12]


def plan_impact(
    request: ModelPrHandoffRequested,
    landing_scope: ModelPrHandoffLandingScopeOverlay | None,
) -> ModelPrHandoffImpact | None:
    """The asks for the request's changed files, or None: no files, or a repo outside the scope."""
    if not request.changed_files:
        return None
    if landing_scope is None or landing_scope.refuses(request.repo):
        return None
    files = tuple(sorted(dict.fromkeys(request.changed_files)))
    looked_up = files[:MAX_IMPACT_FILES]
    asks = (
        ModelPrHandoffImpactAsk(
            key=f"reach:{_digest(*looked_up)}",
            question=EnumCodeGraphQuestion.REACH,
            inputs=looked_up,
        ),
        *(
            ModelPrHandoffImpactAsk(
                key=f"importers:{_digest(path)}",
                question=EnumCodeGraphQuestion.IMPORTERS,
                inputs=(path,),
            )
            for path in looked_up
        ),
    )
    return ModelPrHandoffImpact(
        head_sha=request.expected_head_sha,
        files=files,
        omitted_files=len(files) - len(looked_up),
        asks=asks,
    )


def lookup_commands(
    request: ModelPrHandoffRequested, impact: ModelPrHandoffImpact
) -> list[ModelCodeGraphLookupCommand]:
    """The code graph commands for ``impact.asks``, each keyed to this request on its row."""
    commands: list[ModelCodeGraphLookupCommand] = []
    for ask in impact.asks:
        cid = impact_correlation_id(
            request.handoff_key, request.correlation_id, ask.key
        )
        if ask.question is EnumCodeGraphQuestion.REACH:
            commands.append(
                ModelCodeGraphLookupCommand(
                    correlation_id=cid,
                    question=ask.question,
                    repo=request.repo,
                    paths=ask.inputs,
                )
            )
        else:
            commands.append(
                ModelCodeGraphLookupCommand(
                    correlation_id=cid,
                    question=ask.question,
                    repo=request.repo,
                    path=ask.inputs[0],
                )
            )
    return commands


def drop_reason(
    impact: ModelPrHandoffImpact | None,
    answer: ModelPrHandoffImpactAnswerIngress,
) -> str | None:
    """Why the answer changes nothing, or None when it is recorded."""
    if impact is None:
        return "an impact answer for a request that sent no lookups"
    asked = {a.key: a for a in impact.asks}
    ask = asked.get(answer.ask_key)
    if ask is None:
        return "an impact answer for a key this request never asked"
    if ask.question is not answer.question:
        return "an impact answer whose question is not the one asked under its key"
    if any(a.key == answer.ask_key for a in impact.answers):
        return "a duplicate impact answer; the first one stands"
    return None


def record(
    impact: ModelPrHandoffImpact, answer: ModelPrHandoffImpactAnswerIngress
) -> ModelPrHandoffImpact:
    """``impact`` with the answer kept under its key."""
    kept = ModelPrHandoffImpactAnswer(
        key=answer.ask_key,
        status=answer.status,
        answered_from=answer.answered_from,
        paths=tuple(m.path for m in answer.matches),
        reason=answer.reason,
    )
    return impact.model_copy(update={"answers": (*impact.answers, kept)})


def _is_test(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return (
        path.startswith("tests/")
        or "/tests/" in path
        or name.startswith("test_")
        or name.endswith("_test.py")
    )


def _list(paths: Sequence[str]) -> str:
    shown = ", ".join(paths[:SHOWN_PER_CELL])
    more = len(paths) - SHOWN_PER_CELL
    return (
        f"{len(paths)}: {shown}" + (f", +{more} more" if more > 0 else "")
        if paths
        else "0"
    )


def _unread(answer: ModelPrHandoffImpactAnswer | None) -> str | None:
    """The UNREAD cell for an answer that read nothing, or None when it holds a reading."""
    if answer is None:
        return UNREAD_NO_ANSWER
    if answer.status == "failed" or (
        answer.status == "not-found" and answer.answered_from is None
    ):
        detail = f"{answer.status}: {answer.reason}" if answer.reason else answer.status
        return f"UNREAD ({detail})"
    return None


def render_table(impact: ModelPrHandoffImpact, repo: str, pr_number: int) -> str:
    """The short table at ready, from the answers on the row; markdown, no trailing newline."""
    by_key = {a.key: a for a in impact.answers}
    commits = sorted({a.answered_from for a in impact.answers if a.answered_from})
    graph = (
        ", ".join(f"{repo}@{c[:7]}" for c in commits)
        if commits
        else "no stored version read"
    )
    lines = [
        f"Impact of {repo}#{pr_number} at head {impact.head_sha[:7]} (code graph {graph})",
        "| changed file | dependents (importers) |",
        "|---|---|",
    ]
    reach: ModelPrHandoffImpactAnswer | None = None
    importers: dict[str, ModelPrHandoffImpactAnswer | None] = {}
    for ask in impact.asks:
        found = by_key.get(ask.key)
        if ask.question is EnumCodeGraphQuestion.REACH:
            reach = found
        else:
            importers[ask.inputs[0]] = found
    for path in impact.files:
        if path not in importers:
            lines.append(
                f"| {path} | not looked up (over the {MAX_IMPACT_FILES}-file cap) |"
            )
            continue
        answer = importers[path]
        cell = _unread(answer)
        if cell is None:
            assert answer is not None
            cell = _list(answer.paths)
        lines.append(f"| {path} | {cell} |")
    reach_cell = _unread(reach)
    if reach_cell is not None:
        lines.append(f"reached files: {reach_cell}")
        lines.append(f"reaching tests: {reach_cell}")
    else:
        assert reach is not None
        own = set(impact.files)
        reached = [p for p in reach.paths if p not in own]
        lines.append(
            f"reached files (transitive, non-test): {_list([p for p in reached if not _is_test(p)])}"
        )
        lines.append(f"reaching tests: {_list([p for p in reached if _is_test(p)])}")
    if impact.omitted_files:
        lines.append(
            f"{impact.omitted_files} changed files were not looked up (cap {MAX_IMPACT_FILES})"
        )
    return "\n".join(lines)


__all__: list[str] = [
    "MAX_IMPACT_FILES",
    "UNREAD_NO_ANSWER",
    "drop_reason",
    "lookup_commands",
    "plan_impact",
    "record",
    "render_table",
]
