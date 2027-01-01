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
        by_line: dict[str, ModelDeclarationAnswer] | None = None,
    ) -> None:
        self.calls: list[tuple[str, tuple[str, ...], frozenset[str]]] = []
        self._answer = answer
        self._by_line = by_line or {}

    def handle(
        self, request: ModelLaneDeclarationLineComputeRequest
    ) -> ModelLaneDeclarationLineComputeResult:
        self.calls.append((request.line, request.markers, request.outcome_vocabulary))
        answer = self._by_line.get(request.line, self._answer)
        assert answer is not None
        return ModelLaneDeclarationLineComputeResult(read_declaration=answer)


def _withdrawn(candidates: tuple[str, ...]) -> ModelDeclarationAnswer:
    return ModelDeclarationAnswer(
        reading=EnumDeclarationReading.DECLARED,
        outcome="withdrawn",
        citation_candidates=candidates,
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


def test_one_withdrawal_with_two_equal_candidates_gives_no_citation() -> None:
    reader = CountingReader(answer=_withdrawn((STAMP, STAMP)))
    message = "LANE_RESULT outcome=withdrawn"
    assert final_lane_outcome(message, reader=reader) == "withdrawn"
    assert final_lane_withdrawn_by(message, reader=reader) is None
    result = HandlerRemoteLaneResult(declaration_reader=reader).handle(
        _request(message)
    )
    assert result.declared_outcome == "withdrawn"
    assert result.withdrawn_by is None


def test_two_withdrawals_one_without_candidate_gives_no_citation() -> None:
    reader = CountingReader(
        by_line={
            "LANE_RESULT outcome=withdrawn": _withdrawn((STAMP,)),
            "TERMINAL outcome=withdrawn": _withdrawn(()),
        }
    )
    message = "LANE_RESULT outcome=withdrawn\nTERMINAL outcome=withdrawn"
    assert final_lane_withdrawn_by(message, reader=reader) is None


def test_two_withdrawals_with_same_single_candidate_give_it() -> None:
    reader = CountingReader(
        by_line={
            "LANE_RESULT outcome=withdrawn": _withdrawn((STAMP,)),
            "TERMINAL outcome=withdrawn": _withdrawn((STAMP,)),
        }
    )
    message = "LANE_RESULT outcome=withdrawn\nTERMINAL outcome=withdrawn"
    assert final_lane_withdrawn_by(message, reader=reader) == STAMP


def test_two_withdrawals_with_different_candidates_give_none() -> None:
    reader = CountingReader(
        by_line={
            "LANE_RESULT outcome=withdrawn": _withdrawn((STAMP,)),
            "TERMINAL outcome=withdrawn": _withdrawn((OTHER_STAMP,)),
        }
    )
    message = "LANE_RESULT outcome=withdrawn\nTERMINAL outcome=withdrawn"
    assert final_lane_withdrawn_by(message, reader=reader) is None


def test_trailing_punctuation_is_stripped_before_voting() -> None:
    reader = CountingReader(
        by_line={
            "LANE_RESULT outcome=withdrawn": _withdrawn((STAMP + ".",)),
            "TERMINAL outcome=withdrawn": _withdrawn((STAMP,)),
        }
    )
    message = "LANE_RESULT outcome=withdrawn\nTERMINAL outcome=withdrawn"
    assert final_lane_withdrawn_by(message, reader=reader) == STAMP


def test_json_line_without_withdrawn_by_votes_none() -> None:
    reader = CountingReader(answer=_withdrawn((STAMP,)))
    message = 'LANE_RESULT outcome=withdrawn\n{"outcome": "withdrawn"}'
    assert final_lane_withdrawn_by(message, reader=reader) is None


def test_json_line_with_same_withdrawn_by_agrees() -> None:
    reader = CountingReader(answer=_withdrawn((STAMP,)))
    message = f'LANE_RESULT outcome=withdrawn\n{{"outcome": "withdrawn", "withdrawn-by": "{STAMP}"}}'
    assert final_lane_withdrawn_by(message, reader=reader) == STAMP


def test_a_whole_json_report_keeps_its_citation() -> None:
    reader = CountingReader()
    message = f'{{"outcome": "withdrawn", "withdrawn-by": "{STAMP}"}}'
    assert final_lane_withdrawn_by(message, reader=reader) == STAMP
    assert final_lane_withdrawn_by('{"outcome": "withdrawn"}', reader=reader) is None
    assert reader.calls == []


def test_two_different_candidates_on_one_line_give_none() -> None:
    reader = CountingReader(answer=_withdrawn((STAMP, OTHER_STAMP)))
    message = "LANE_RESULT outcome=withdrawn"
    assert final_lane_withdrawn_by(message, reader=reader) is None


def test_withdrawn_and_done_give_unknown_and_no_citation() -> None:
    reader = CountingReader(
        by_line={
            "LANE_RESULT outcome=withdrawn": _withdrawn((STAMP,)),
            "TERMINAL outcome=done": _done(),
        }
    )
    message = "LANE_RESULT outcome=withdrawn\nTERMINAL outcome=done"
    assert final_lane_outcome(message, reader=reader) == "unknown"
    assert final_lane_withdrawn_by(message, reader=reader) is None


def test_reader_is_called_only_for_marker_lines_in_order() -> None:
    reader = CountingReader(answer=_done())
    message = (
        "LANE_RESULT outcome=done\n"
        "  TERMINAL outcome=done  \n"
        "TERMINALLY done\n"
        "LANE_RESULT\n"
        "LANE_RESULT outcome=done\n"
        "A plain sentence."
    )
    assert final_lane_outcome(message, reader=reader) == "done"
    assert reader.calls == [
        ("LANE_RESULT outcome=done", ("LANE_RESULT", "TERMINAL"), LANE_OUTCOMES),
        ("TERMINAL outcome=done", ("LANE_RESULT", "TERMINAL"), LANE_OUTCOMES),
        ("LANE_RESULT", ("LANE_RESULT", "TERMINAL"), LANE_OUTCOMES),
        ("LANE_RESULT outcome=done", ("LANE_RESULT", "TERMINAL"), LANE_OUTCOMES),
    ]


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
