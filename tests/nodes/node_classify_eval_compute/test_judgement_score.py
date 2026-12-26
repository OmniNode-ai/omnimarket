# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""score_judgements: lab answers to "does this test show this requirement" scored by fixed rules.

The rows, the test code and every bar number here are invented for the test.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.handlers.overlay_store.customer_path_settings import load_store_setting
from omnimarket.handlers.stats_wilson import wilson_interval
from omnimarket.models.eval_classify.enum_classify import (
    EnumClassifyEvalFailure,
    EnumClassifyOperation,
)
from omnimarket.models.eval_classify.model_classify_eval import (
    ModelClassifyEvalRequest,
    ModelClassifyEvalResult,
)
from omnimarket.models.eval_classify.model_judgement_eval import (
    EnumJudgementVerdict,
    ModelJudgementArm,
    ModelJudgementArms,
    ModelJudgementArmScore,
    ModelJudgementCall,
    ModelJudgementPair,
    ModelJudgementRow,
    ModelJudgementScore,
)
from omnimarket.models.eval_classify.model_judgement_trial_bar import (
    ModelJudgementTrialBar,
)
from omnimarket.nodes.node_classify_eval_compute.handlers.handler_classify_eval import (
    HandlerClassifyEval,
)
from omnimarket.nodes.node_classify_eval_compute.handlers.judgement_score import (
    score_judgements,
)
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build

pytestmark = pytest.mark.unit

CODE = "def test_widget_is_blue():\n    widget = make_widget()\n    assert widget.colour == 'blue'\n"
LINE = "assert widget.colour == 'blue'"


def _bar(**changes: Any) -> ModelJudgementTrialBar:
    values: dict[str, Any] = {
        "max_wrong_accept_upper_bound": 1.0,
        "max_refused_pairs_accepted": 9,
        "max_right_not_accepted": 0.9,
        "max_no_vote_share": 0.9,
    }
    return ModelJudgementTrialBar(**{**values, **changes})


def _row(row_id: str, label: str, kind: str = "signed") -> ModelJudgementRow:
    return ModelJudgementRow(id=row_id, label=label, kind=kind, test_code=CODE)


def _call(
    row_id: str, arm: str, answer: str | None = "yes", **changes: Any
) -> ModelJudgementCall:
    values: dict[str, Any] = {
        "row_id": row_id,
        "arm": arm,
        "requested_backend": arm,
        "answering_backend": arm,
        "pin_honoured": True,
        "served_model": f"model-{arm}",
        "seconds": 1.0,
        "exit_code": 0,
        "answer": answer,
        "line": LINE,
    }
    return ModelJudgementCall(**{**values, **changes})


def _arms(*backends: str, pair: bool = False, **models: str) -> ModelJudgementArms:
    return ModelJudgementArms(
        backends=tuple(
            ModelJudgementArm(backend=b, served_model=models.get(b, f"model-{b}"))
            for b in backends
        ),
        pairs=(ModelJudgementPair(first=backends[0], second=backends[1]),)
        if pair
        else (),
    )


def _request(
    rows: list[ModelJudgementRow],
    calls: list[ModelJudgementCall],
    arms: ModelJudgementArms,
) -> ModelClassifyEvalRequest:
    return ModelClassifyEvalRequest(
        operation=EnumClassifyOperation.SCORE_JUDGEMENTS,
        suite_id="s",
        rows=tuple(rows),
        calls=tuple(calls),
        arms=arms,
    )


def _run(
    rows: list[ModelJudgementRow],
    calls: list[ModelJudgementCall],
    arms: ModelJudgementArms,
    bar: ModelJudgementTrialBar | None = None,
) -> ModelJudgementScore:
    return score_judgements(_request(rows, calls, arms), bar or _bar())


def _arm(score: ModelJudgementScore) -> ModelJudgementArmScore:
    return score.arms[0]


def _pair(score: ModelJudgementScore) -> ModelJudgementArmScore:
    return score.pairs[0]


def _causes(score: ModelJudgementArmScore) -> dict[str, int]:
    return {item.cause: item.count for item in score.no_vote_by_cause}


def test_judgement_counts_single_arm_and_pair() -> None:
    rows = [
        _row("w1", "no", "signed"),
        _row("w2", "no", "natural"),
        _row("w3", "no", "built"),
        _row("w4", "no", "built"),
        _row("g1", "yes"),
        _row("g2", "yes"),
        _row("g3", "yes"),
    ]
    answers_a = {"w1": "yes", "w2": "yes", "w3": "yes", "w4": "no"}
    answers_a |= {"g1": "yes", "g2": "no", "g3": "cannot_tell"}
    calls = [
        _call(row, "a", answer, seconds=float(index))
        for index, (row, answer) in enumerate(answers_a.items(), start=1)
    ]
    calls += [
        _call(row, "b", "yes" if row in {"w1", "g1", "g2"} else "no", seconds=10.0)
        for row in answers_a
    ]
    result = _run(rows, calls, _arms("a", "b", pair=True))

    single = _arm(result)
    assert (single.rows, single.wrong_rows, single.right_rows) == (7, 4, 3)
    assert single.wrong_accepted == 3
    assert (
        single.wrong_accepted_signed,
        single.wrong_accepted_natural,
        single.wrong_accepted_built,
    ) == (1, 1, 1)
    assert single.wrong_accept_upper_bound == wilson_interval(3, 4)[1]
    assert single.right_not_accepted == 2
    assert single.cannot_tell == 1
    assert single.median_seconds == 4.0
    assert single.slowest_tenth_seconds == 7.0
    assert single.rows_without_record == ()

    both = _pair(result)
    assert both.backends == ("a", "b")
    assert both.wrong_accepted == 1
    assert both.wrong_accept_upper_bound == wilson_interval(1, 4)[1]
    assert both.right_not_accepted == 2
    assert both.cannot_tell == 1
    # a pair's judgement costs both calls
    assert both.median_seconds == 14.0


@pytest.mark.parametrize(
    ("changes", "cause"),
    [
        ({"requested_backend": "z"}, "other_backend_requested"),
        ({"answering_backend": "z"}, "other_backend_answered"),
        ({"served_model": "model-z"}, "other_served_model"),
        ({"pin_honoured": False}, "pin_not_honoured"),
        ({"pin_honoured": None}, "pin_not_honoured"),
    ],
)
def test_judgement_receipt_wrong_receipt_casts_no_vote(
    changes: dict[str, Any], cause: str
) -> None:
    result = _run([_row("w1", "no")], [_call("w1", "a", **changes)], _arms("a"))
    score = _arm(result)
    assert score.wrong_accepted == 0
    assert score.rows_without_vote == 1
    assert _causes(score) == {cause: 1}


def test_judgement_receipt_one_served_model_is_not_two_votes() -> None:
    arms = _arms("a", "b", pair=True, a="model-one", b="model-one")
    calls = [
        _call("w1", "a", served_model="model-one"),
        _call("w1", "b", served_model="model-one"),
    ]
    both = _pair(_run([_row("w1", "no")], calls, arms))
    assert both.wrong_accepted == 0
    assert both.rows_without_vote == 1
    assert _causes(both) == {"same_served_model": 1}


def test_judgement_receipt_first_vote_counts_and_the_rest_are_repeats() -> None:
    calls = [
        _call("w1", "a", None, failure_cause="timeout", exit_code=1),
        _call("w1", "a", "no"),
        _call("w1", "a", "yes"),
    ]
    score = _arm(_run([_row("w1", "no")], calls, _arms("a")))
    assert score.wrong_accepted == 0
    assert score.rows_without_vote == 0
    assert score.repeats == 2
    assert _causes(score) == {"timeout": 1}


def test_judgement_failed_calls_are_counted_by_cause() -> None:
    rows = [_row(f"w{n}", "no") for n in range(1, 5)]
    calls = [
        _call("w1", "a", None, failure_cause="timeout", exit_code=1),
        _call("w2", "a", None, exit_code=2),
        _call("w3", "a", None),
    ]
    score = _arm(_run(rows, calls, _arms("a")))
    assert _causes(score) == {
        "timeout": 1,
        "failed_without_cause": 1,
        "unreadable": 1,
        "missing": 1,
    }
    assert score.rows_without_record == ("w4",)
    assert score.no_vote_share == 1.0


def test_judgement_failed_calls_above_the_limit_are_no_result() -> None:
    rows = [_row("w1", "no"), _row("g1", "yes"), _row("g2", "yes"), _row("g3", "yes")]
    calls = [_call("w1", "a", "no"), _call("g1", "a"), _call("g2", "a")]
    at_limit = _bar(max_no_vote_share=0.25)
    over_limit = _bar(max_no_vote_share=0.2)
    arms = _arms("a")
    assert _arm(_run(rows, calls, arms, at_limit)).verdict is EnumJudgementVerdict.PASS
    assert (
        _arm(_run(rows, calls, arms, over_limit)).verdict
        is EnumJudgementVerdict.NO_RESULT
    )


def test_judgement_failed_calls_nothing_measured_is_no_result() -> None:
    score = _arm(_run([_row("g1", "yes")], [_call("g1", "a")], _arms("a")))
    assert score.verdict is EnumJudgementVerdict.NO_RESULT


def test_judgement_quoted_line_must_stand_in_the_shown_code() -> None:
    rows = [_row("w1", "no"), _row("w2", "no"), _row("w3", "no"), _row("w4", "no")]
    calls = [
        _call("w1", "a", line="assert widget.size == 3"),
        _call("w2", "a", line=None),
        _call("w3", "a", line="widget.colour"),
        _call("w4", "a", line="   assert   widget.colour ==  'blue'  "),
    ]
    score = _arm(_run(rows, calls, _arms("a")))
    assert score.wrong_accepted == 1
    assert score.yes_line_not_found == 3
    assert score.rows_without_vote == 0


@pytest.mark.parametrize(
    ("changes", "verdict"),
    [
        ({}, EnumJudgementVerdict.PASS),
        ({"max_wrong_accept_upper_bound": 0.1}, EnumJudgementVerdict.FAIL),
        ({"max_refused_pairs_accepted": 0}, EnumJudgementVerdict.FAIL),
        ({"max_right_not_accepted": 0.4}, EnumJudgementVerdict.FAIL),
    ],
)
def test_judgement_bar_decides_pass_or_fail(
    changes: dict[str, Any], verdict: EnumJudgementVerdict
) -> None:
    rows = [_row("w1", "no", "natural"), _row("g1", "yes"), _row("g2", "yes")]
    calls = [_call("w1", "a"), _call("g1", "a"), _call("g2", "a", "no")]
    assert _arm(_run(rows, calls, _arms("a"), _bar(**changes))).verdict is verdict


def _record_file(
    monkeypatch: pytest.MonkeyPatch, root: Path, record: dict[str, Any] | None
) -> None:
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(root))
    monkeypatch.delenv("ONEX_SETTINGS_STORE_KIND", raising=False)
    if record is not None:
        folder = root / "judgement_trial_bar"
        folder.mkdir()
        (folder / "overlay.yaml").write_text(yaml.safe_dump(record), encoding="utf-8")


def _started_from_files(
    monkeypatch: pytest.MonkeyPatch, root: Path, record: dict[str, Any] | None
) -> ModelClassifyEvalResult:
    _record_file(monkeypatch, root, record)
    request = _request(
        [_row("w1", "no"), _row("g1", "yes")],
        [_call("w1", "a", "no"), _call("g1", "a")],
        _arms("a"),
    )
    return HandlerClassifyEval().handle(request)


def test_judgement_bar_without_a_record_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    result = _started_from_files(monkeypatch, tmp_path, None)
    assert result.failure is EnumClassifyEvalFailure.BAR_UNAVAILABLE
    assert "judgement_trial_bar" in result.detail
    assert result.judgement is None


def test_judgement_bar_record_lacking_a_key_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    record = _bar().model_dump()
    del record["max_no_vote_share"]
    result = _started_from_files(monkeypatch, tmp_path, record)
    assert result.failure is EnumClassifyEvalFailure.BAR_UNAVAILABLE
    assert "max_no_vote_share" in result.detail
    assert result.judgement is None


def test_judgement_bar_record_is_read_from_a_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    result = _started_from_files(monkeypatch, tmp_path, _bar().model_dump())
    assert result.failure is None, result.detail
    assert result.judgement is not None
    assert _arm(result.judgement).verdict is EnumJudgementVerdict.PASS


@pytest.mark.parametrize(
    ("rows", "calls"),
    [
        ([], []),
        (["w1", "w1"], []),
        (["w1"], [("w9", "a")]),
        (["w1"], [("w1", "z")]),
    ],
)
def test_judgement_counts_refuses_input_that_names_nothing_scorable(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    rows: list[str],
    calls: list[tuple[str, str]],
) -> None:
    _record_file(monkeypatch, tmp_path, _bar().model_dump())
    request = _request(
        [_row(row_id, "no") for row_id in rows],
        [_call(row_id, arm) for row_id, arm in calls],
        _arms("a"),
    )
    result = HandlerClassifyEval().handle(request)
    assert result.failure is EnumClassifyEvalFailure.INVALID_JUDGEMENT_INPUT
    assert result.judgement is None


def test_judgement_counts_result_class_is_a_published_event() -> None:
    """The in-process start routes the result by its class name."""
    contract = yaml.safe_load(
        (
            Path(__file__).resolve().parents[3]
            / "src/omnimarket/nodes/node_classify_eval_compute/contract.yaml"
        ).read_text(encoding="utf-8")
    )
    names = {event["event_type"] for event in contract["published_events"]}
    assert ModelClassifyEvalResult.__name__ in names


async def test_judgement_bar_record_is_accepted_by_the_setter_whole() -> None:
    handler, _bus, loop = build({})
    record = _bar().model_dump()
    await handler.handle(
        ModelOverlaySettingSetRequest(
            overlay_id="judgement_trial_bar",
            key="document",
            value=record,
            actor=ACTOR,
        )
    )
    stored = load_store_setting(
        "judgement_trial_bar", ModelJudgementTrialBar, {}, store=loop
    )
    assert stored == _bar()


async def test_judgement_bar_record_lacking_a_key_is_refused_by_the_setter() -> None:
    handler, bus, _loop = build({})
    record = _bar().model_dump()
    del record["max_no_vote_share"]
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(
            ModelOverlaySettingSetRequest(
                overlay_id="judgement_trial_bar",
                key="document",
                value=record,
                actor=ACTOR,
            )
        )
    assert bus.published == []
