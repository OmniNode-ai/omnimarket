# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Citation votes of final_lane_withdrawn_by (OMN-28838)."""

from __future__ import annotations

import pytest

from omnimarket.enums.enum_declaration_reading import EnumDeclarationReading
from omnimarket.models.model_declaration_line import (
    ModelDeclarationAnswer,
    ModelDeclarationMarkers,
    ModelLaneDeclarationLineComputeRequest,
    ModelLaneDeclarationLineComputeResult,
)
from omnimarket.models.remote_lane_close import (
    LANE_OUTCOMES,
    ModelRemoteLaneResultRequest,
)
from omnimarket.nodes.node_remote_lane_close_compute.container.container_declaration_line import (
    DECLARATION_MARKERS,
)
from omnimarket.nodes.node_remote_lane_close_compute.handlers.handler_remote_lane_result import (
    HandlerRemoteLaneResult,
    final_lane_outcome,
    final_lane_withdrawn_by,
)

STAMP = "2026-12-30T19:17:48Z"
OTHER_STAMP = "2026-12-31T09:00:00Z"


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


def _prose() -> ModelDeclarationAnswer:
    return ModelDeclarationAnswer(
        reading=EnumDeclarationReading.NONE,
        outcome=None,
        citation_candidates=(),
    )


def _done() -> ModelDeclarationAnswer:
    return ModelDeclarationAnswer(
        reading=EnumDeclarationReading.DECLARED,
        outcome="done",
        citation_candidates=(),
    )


def _request(message: str) -> ModelRemoteLaneResultRequest:
    return ModelRemoteLaneResultRequest(
        engine_exit_code=0, final_message=message, brief=""
    )


@pytest.mark.parametrize(
    ("message", "citation"),
    [
        (f"LANE_RESULT outcome=withdrawn withdrawn-by={STAMP}", STAMP),
        (
            f"LANE_RESULT outcome=withdrawn withdrawn-by={STAMP} withdrawn-by={STAMP}",
            None,
        ),
        (
            f"LANE_RESULT outcome=withdrawn withdrawn-by={STAMP} withdrawn-by={OTHER_STAMP}",
            None,
        ),
        (
            f"LANE_RESULT outcome=withdrawn withdrawn-by={STAMP}\nTERMINAL outcome=withdrawn",
            None,
        ),
        (
            f"LANE_RESULT outcome=withdrawn withdrawn-by={STAMP}\n"
            f"TERMINAL outcome=withdrawn withdrawn-by={STAMP}",
            STAMP,
        ),
        (
            f"LANE_RESULT outcome=withdrawn withdrawn-by={STAMP}\n"
            f"TERMINAL outcome=withdrawn withdrawn-by={OTHER_STAMP}",
            None,
        ),
        (
            f"LANE_RESULT outcome=withdrawn withdrawn-by={STAMP}.\n"
            f"TERMINAL outcome=withdrawn withdrawn-by={STAMP}",
            STAMP,
        ),
        (
            f'LANE_RESULT outcome=withdrawn withdrawn-by={STAMP}\n{{"outcome": "withdrawn"}}',
            None,
        ),
        (
            f"LANE_RESULT outcome=withdrawn withdrawn-by={STAMP}\n"
            f'{{"outcome": "withdrawn", "withdrawn-by": "{STAMP}"}}',
            STAMP,
        ),
    ],
)
def test_every_declaration_of_a_withdrawal_votes_on_its_citation(
    message: str, citation: str | None
) -> None:
    assert final_lane_outcome(message) == "withdrawn"
    assert final_lane_withdrawn_by(message) == citation
    result = HandlerRemoteLaneResult().handle(_request(message))
    assert (result.declared_outcome, result.withdrawn_by) == ("withdrawn", citation)


def test_a_whole_json_report_keeps_its_citation() -> None:
    reader = CountingReader()
    message = f'{{"outcome": "withdrawn", "withdrawn-by": "{STAMP}"}}'
    assert final_lane_withdrawn_by(message, reader=reader) == STAMP
    assert final_lane_withdrawn_by('{"outcome": "withdrawn"}', reader=reader) is None
    assert reader.calls == []


def test_withdrawn_and_done_give_unknown_and_no_citation() -> None:
    message = (
        f"LANE_RESULT outcome=withdrawn withdrawn-by={STAMP}\nTERMINAL outcome=done"
    )
    assert final_lane_outcome(message) == "unknown"
    assert final_lane_withdrawn_by(message) is None


def test_reader_is_called_only_for_marker_lines_without_a_cell_in_order() -> None:
    reader = CountingReader(answer=_prose())
    message = (
        "LANE_RESULT outcome=done\n"
        "  TERMINAL is queued  \n"
        "TERMINALLY done\n"
        "LANE_RESULT\n"
        "LANE_RESULT\u00a0outcome=done\n"
        "TERMINAL outcome=done `was outcome=done.`\n"
        "A plain sentence."
    )
    assert final_lane_outcome(message, reader=reader) == "unknown"
    assert reader.calls == [
        ("TERMINAL is queued", ("LANE_RESULT", "TERMINAL"), LANE_OUTCOMES),
        ("LANE_RESULT", ("LANE_RESULT", "TERMINAL"), LANE_OUTCOMES),
    ]


def test_only_prose_is_left_out_and_every_other_answer_keeps_unknown() -> None:
    message = "LANE_RESULT outcome=done\nTERMINAL is queued"
    assert final_lane_outcome(message, reader=CountingReader(_prose())) == "done"
    assert final_lane_outcome(message, reader=CountingReader(_done())) == "unknown"


def test_the_markers_are_the_contract_words_in_contract_order() -> None:
    assert DECLARATION_MARKERS == ("LANE_RESULT", "TERMINAL")


@pytest.mark.parametrize(
    "section",
    [
        {},
        {"declaration_markers": []},
        {"declaration_markers": ["LANE_RESULT", ""]},
        {"declaration_markers": ["LANE_RESULT", 7]},
        {"declaration_markers": "TERMINAL"},
        None,
    ],
)
def test_a_contract_without_usable_markers_is_refused(section: object) -> None:
    with pytest.raises(ValueError, match=r"declaration_markers|valid dictionary"):
        ModelDeclarationMarkers.model_validate(section)


def test_a_malformed_line_beside_a_declared_one_gives_unknown() -> None:
    class ByLine:
        def handle(
            self, request: ModelLaneDeclarationLineComputeRequest
        ) -> ModelLaneDeclarationLineComputeResult:
            broken = request.line.endswith("outcome=")
            return ModelLaneDeclarationLineComputeResult(
                read_declaration=ModelDeclarationAnswer(
                    reading=EnumDeclarationReading.MALFORMED
                    if broken
                    else EnumDeclarationReading.DECLARED,
                    outcome=None if broken else "done",
                    citation_candidates=(),
                )
            )

    message = "LANE_RESULT outcome=done\nLANE_RESULT outcome="
    assert final_lane_outcome(message, reader=ByLine()) == "unknown"
    assert final_lane_outcome("LANE_RESULT outcome=done", reader=ByLine()) == "done"
