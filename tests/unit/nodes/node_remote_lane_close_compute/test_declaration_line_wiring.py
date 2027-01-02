# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The wiring checks of OMN-28838: one classification per eligible line for a whole close,
citations read from the decision's candidates and never from the raw line again, and the two
roads by which the closer takes the declaration-line decision.

The counting stand-in answers nothing about the rule; the roads that need a real decision are
red while the body of node_lane_declaration_line_compute is unfilled, like the criteria checks.
"""

from __future__ import annotations

import pytest

from omnimarket.enums.enum_declaration_reading import EnumDeclarationReading
from omnimarket.handlers.handler_packaged_contract_loader import (
    load_packaged_contract_section,
)
from omnimarket.models.model_declaration_line import (
    ModelDeclarationAnswer,
    ModelLaneDeclarationLineComputeRequest,
    ModelLaneDeclarationLineComputeResult,
)
from omnimarket.models.remote_lane_close import (
    LANE_OUTCOMES,
    ModelRemoteLaneResultRequest,
)
from omnimarket.nodes.node_lane_declaration_line_compute.handlers.handler_lane_declaration_line_compute import (
    HandlerLaneDeclarationLineCompute,
)
from omnimarket.nodes.node_remote_lane_close_compute.container.container_declaration_line import (
    DECLARATION_LINE,
)
from omnimarket.nodes.node_remote_lane_close_compute.handlers import (
    handler_remote_lane_result,
)
from omnimarket.nodes.node_remote_lane_close_compute.handlers.handler_remote_lane_result import (
    HandlerRemoteLaneResult,
    final_lane_outcome,
    final_lane_withdrawn_by,
)

REPORT_WITH_TWO_MARKER_LINES = (
    "Introductory prose.\n"
    "```\nLANE_RESULT outcome=partial\n```\n"
    "TERMINAL accepted (ledger row of the close). The lane is complete.\n"
    '{"outcome": "done"}\n'
    "LANE_RESULT outcome=done"
)
PROSE_LINE = "TERMINAL accepted (ledger row of the close). The lane is complete."


class CountingReader:
    """A stand-in decision: it records every call and answers one fixed reading."""

    def __init__(
        self,
        answer: ModelDeclarationAnswer | None = None,
    ) -> None:
        self.calls: list[tuple[str, tuple[str, ...], frozenset[str]]] = []
        self._answer = answer

    def handle(
        self, request: ModelLaneDeclarationLineComputeRequest
    ) -> ModelLaneDeclarationLineComputeResult:
        self.calls.append((request.line, request.markers, request.outcome_vocabulary))
        assert self._answer is not None
        return ModelLaneDeclarationLineComputeResult(read_declaration=self._answer)


PROSE = ModelDeclarationAnswer(
    reading=EnumDeclarationReading.NONE, outcome=None, citation_candidates=()
)


def _request(message: str) -> ModelRemoteLaneResultRequest:
    return ModelRemoteLaneResultRequest(
        engine_exit_code=0, final_message=message, brief=""
    )


def test_each_eligible_line_is_classified_once_for_a_whole_close() -> None:
    """The outcome and the withdrawal take one answer, never two (OMN-28838)."""
    reader = CountingReader(answer=PROSE)
    closer = HandlerRemoteLaneResult(declaration_reader=reader)
    result = closer.handle(_request(REPORT_WITH_TWO_MARKER_LINES))
    assert result.declared_outcome == "unknown"
    assert result.withdrawn_by is None
    assert reader.calls == [
        (PROSE_LINE, handler_remote_lane_result.DECLARATION_MARKERS, LANE_OUTCOMES)
    ]


def test_an_empty_citation_beside_a_filled_one_leaves_the_filled_one() -> None:
    """A withdrawn-by cell without a value cites nothing, as before OMN-28838."""
    line = (
        "LANE_RESULT outcome=withdrawn withdrawn-by= withdrawn-by=2026-12-30T19:17:48Z"
    )
    assert final_lane_withdrawn_by(line) == "2026-12-30T19:17:48Z"


@pytest.mark.parametrize(
    "cells",
    [
        "withdrawn-by=2026-12-30T19:17:48Z withdrawn-by=2026-12-30T19:17:48Z",
        "withdrawn-by=. withdrawn-by=2026-12-30T19:17:48Z",
        "withdrawn-by=",
    ],
)
def test_two_filled_citations_or_none_give_no_citation(cells: str) -> None:
    """Empty values go before the count, punctuation only after it."""
    line = f"LANE_RESULT outcome=withdrawn {cells}"
    assert final_lane_outcome(line) == "withdrawn"
    assert final_lane_withdrawn_by(line) is None


def test_the_contract_order_keeps_the_role_of_each_marker() -> None:
    """Prose behind TERMINAL is no declaration; LANE_RESULT without an outcome stays unknown."""
    declared = "LANE_RESULT outcome=done"
    assert final_lane_outcome(f"TERMINAL describes progress\n{declared}") == "done"
    assert (
        final_lane_outcome(f"LANE_RESULT describes progress\n{declared}") == "unknown"
    )


def test_a_quoted_citation_counts_as_before() -> None:
    """A backtick directly before the cell hides it from the closer, before and after OMN-28838."""
    line = "LANE_RESULT outcome=withdrawn `withdrawn-by=2026-12-30T19:17:48Z`"
    assert final_lane_outcome(line) == "withdrawn"
    assert final_lane_withdrawn_by(line) is None


def test_the_closer_takes_the_injected_reader_by_constructor() -> None:
    """Road one: an explicitly injected decision answers, and nothing is resolved."""
    message = _request(f"{PROSE_LINE}\nLANE_RESULT outcome=done")
    reader = CountingReader(
        answer=ModelDeclarationAnswer(
            reading=EnumDeclarationReading.MALFORMED,
            outcome=None,
            citation_candidates=(),
        )
    )
    closer = HandlerRemoteLaneResult(declaration_reader=reader)
    assert closer.handle(message).declared_outcome == "unknown"
    assert len(reader.calls) == 1
    assert HandlerRemoteLaneResult().handle(message).declared_outcome == "done"


def _spy_declaration_line(monkeypatch, calls: list[str]) -> None:
    def spy(self, request):
        calls.append(request.line)
        return ModelLaneDeclarationLineComputeResult(read_declaration=PROSE)

    monkeypatch.setattr(HandlerLaneDeclarationLineCompute, "handle", spy)


def test_the_closer_without_an_argument_calls_the_bound_declaration_line(
    monkeypatch,
) -> None:
    """Road two: with no injection the closer uses the container's DECLARATION_LINE."""
    calls: list[str] = []
    _spy_declaration_line(monkeypatch, calls)
    closer = HandlerRemoteLaneResult()
    assert closer._declaration_reader is DECLARATION_LINE
    result = closer.handle(_request("LANE_RESULT outcome=done\nTERMINAL partial"))
    assert result.declared_outcome == "done"
    assert calls == ["TERMINAL partial"]


def test_the_ordinary_start_closes_a_withdrawn_lane_through_the_bound_decision(
    tmp_path, monkeypatch
) -> None:
    """The public start of a lane reaches the bound decision and its citation reaches the TERMINAL row."""
    from omnimarket.nodes.node_remote_lane_start_effect.adapters.adapter_scripted_transport import (
        ModelScriptedTransportScript,
    )
    from omnimarket.nodes.node_remote_lane_start_orchestrator.tests.lane_start_fixtures import (
        Rig,
        cells,
        request,
        stream_result,
    )

    stamp = "2026-12-30T19:17:48Z"
    line = f"LANE_RESULT outcome=withdrawn withdrawn-by={stamp}"
    calls: list[tuple[bool, str, tuple[str, ...], frozenset[str]]] = []

    def spy(self, asked):
        calls.append(
            (
                self is DECLARATION_LINE,
                asked.line,
                asked.markers,
                asked.outcome_vocabulary,
            )
        )
        return ModelLaneDeclarationLineComputeResult(read_declaration=PROSE)

    monkeypatch.setattr(HandlerLaneDeclarationLineCompute, "handle", spy)
    rig = Rig(
        tmp_path,
        ModelScriptedTransportScript(
            exit_polls=1,
            log_lines=(
                stream_result(
                    f"{PROSE_LINE}\n{line}\nDELEGATION delegated=0 reason=not-attempted:withdrawn"
                ),
            ),
        ),
    )
    rig.orchestrator.run(request())
    assert calls == [
        (
            True,
            PROSE_LINE,
            handler_remote_lane_result.DECLARATION_MARKERS,
            LANE_OUTCOMES,
        )
    ]
    [terminal] = rig.ledger_rows("TERMINAL")
    assert cells(terminal)["outcome"] == "withdrawn"
    assert cells(terminal)["withdrawn-by"] == stamp


def test_the_contract_declares_the_decision_the_container_binds() -> None:
    declared = load_packaged_contract_section(
        "node_remote_lane_close_compute", "in_process_handlers"
    )["declaration_line"]["handler"]
    bound = type(DECLARATION_LINE)
    assert (declared["module"], declared["class"]) == (
        bound.__module__,
        bound.__qualname__,
    )
