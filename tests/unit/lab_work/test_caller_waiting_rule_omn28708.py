# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28708 -- two cases of the waiting that the command-level checks let through.

A ceiling that is not above zero is refused as a ceiling, not waited on for no time; and a host first heard
during the wait is news even when every host heard before has gone silent.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.models.model_lab_pool_place import (
    EnumPlacementDecision,
    EnumRefusalReason,
    ModelPlacement,
)
from omnimarket.models.model_lab_unit_wait import (
    EnumLabUnitWaitExit,
    EnumLabUnitWaitStep,
    ModelLabUnitHostReason,
    ModelLabUnitWaitVerdict,
)
from omnimarket.models.model_lab_unit_wait_setting import ModelLabUnitPlaceOutcome
from omnimarket.nodes.node_lab_placement_compute.handlers.handler_lab_unit_wait import (
    effective_wait,
    exit_word,
    next_step,
    reasons,
)
from omnimarket.nodes.node_lab_work_unit_effect.handlers import (
    handler_lab_unit_wait_effect,
)
from tests.unit.lab_work.waiting_pool import FREE, FULL, SETTING, Pool

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("lab_admit_limits")]


@pytest.mark.parametrize(
    ("asked", "ceiling", "seconds"),
    [
        (None, 600, None),
        (0, 600, None),
        (-1, 600, None),
        (100, None, None),
        (100, 0, None),
        (100, -5, None),
        (100, 600, 100),
        (600, 100, 100),
    ],
)
def test_lab_unit_waits_for_a_place_only_under_numbers_above_zero(
    asked: int | None, ceiling: int | None, seconds: int | None
) -> None:
    assert effective_wait(asked, ceiling) == seconds


@pytest.mark.parametrize("stored", [0, -5])
def test_lab_unit_waits_for_a_place_and_says_why_it_does_not(
    stored: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pool = Pool(monkeypatch, tmp_path)
    pool.settings.document = {SETTING: stored}
    pool.opening("worker-a", FULL)
    done = pool.run()
    assert done.code == 75, done.result.output
    assert "lab-work: not waiting" in done.result.stderr


def test_lab_unit_waits_for_a_place_on_an_unheard_host_while_the_others_are_silent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pool = Pool(monkeypatch, tmp_path)
    pool.opening("worker-a", FULL)
    pool.opening("worker-c", FULL)
    pool.every("worker-b", FREE, start=31)
    done = pool.run()
    assert [(s.host, s.at) for s in pool.sent] == [("worker-b", 31)], done.result.output


@pytest.mark.parametrize(
    ("dry_run", "placed", "deadline", "word"),
    [
        (False, True, None, EnumLabUnitWaitStep.SEND),
        (False, True, 122.0, EnumLabUnitWaitStep.GIVE_UP),
        (True, True, None, EnumLabUnitWaitStep.SHOWN),
        (True, False, None, EnumLabUnitWaitStep.END),
    ],
    ids=["placed", "placed_at_the_deadline", "dry_run_placed", "dry_run_refused"],
)
def test_lab_unit_waits_for_a_place_and_only_one_word_of_the_rule_sends(
    dry_run: bool,
    placed: bool,
    deadline: float | None,
    word: EnumLabUnitWaitStep,
) -> None:
    verdict = next_step(
        wait_asked=100,
        dry_run=dry_run,
        placed=placed,
        refusal="" if placed else "over_capacity",
        ceiling_read=True,
        effective_wait=100,
        previous_deadline=deadline,
        now=122.0,
        newer_reading=True,
    )
    assert verdict.step is word


def test_lab_unit_waits_for_a_place_not_when_a_failed_read_says_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A read that failed with an empty error text is still a failed read."""

    def _silent_failure(*_a: object, **_k: object) -> object:
        raise NodeOverlayError("")

    monkeypatch.setattr(
        handler_lab_unit_wait_effect, "load_store_setting", _silent_failure
    )
    pool = Pool(monkeypatch, tmp_path)
    pool.opening("worker-a", FULL)
    done = pool.run()
    assert pool.sent == [], done.result.output
    assert done.code == 75, done.result.output
    assert "lab-work: not waiting: \n" in done.result.stderr, done.result.stderr
    assert "stored None" not in done.result.stderr, done.result.stderr


@pytest.mark.parametrize(
    ("step", "refusal", "unjudged", "word"),
    [
        ("shown", "", False, "shown"),
        ("give_up", "over_capacity", False, "gave_up"),
        ("give_up", "could_not_check", True, "gave_up"),
        ("end", "could_not_check", True, "nothing_judged"),
        ("end", "over_capacity", False, "refused"),
        ("end", "", True, "refused"),
        ("not_waiting", "over_capacity", False, "refused"),
    ],
)
def test_lab_unit_waits_for_a_place_and_names_one_way_to_end(
    step: str, refusal: str, unjudged: bool, word: str
) -> None:
    verdict = ModelLabUnitWaitVerdict(step=EnumLabUnitWaitStep(step))
    assert exit_word(verdict, refusal, unjudged) is EnumLabUnitWaitExit(word)


def test_lab_unit_wait_changes_nothing_else_in_the_reasons_but_the_needed_words() -> (
    None
):
    said = reasons(
        host_reasons=(
            ModelLabUnitHostReason(
                host_name="'alpha'", reason="missing tools ['alpha', 'beta']"
            ),
            ModelLabUnitHostReason(host_name="worker-b", reason="alpha is busy"),
        ),
        need_tools=("alpha",),
    )
    assert said == (
        "'alpha': missing tools ['<needed>', 'beta']; worker-b: alpha is busy"
    )
    assert reasons(host_reasons=(), need_tools=("alpha",)) == ""


@pytest.mark.parametrize("step", list(EnumLabUnitWaitStep))
@pytest.mark.parametrize(
    ("word", "code"),
    [
        (EnumLabUnitWaitExit.SHOWN, 0),
        (EnumLabUnitWaitExit.GAVE_UP, 75),
        (EnumLabUnitWaitExit.NOTHING_JUDGED, 69),
        (EnumLabUnitWaitExit.REFUSED, 75),
    ],
)
def test_lab_unit_wait_changes_nothing_else_the_caller_maps_the_word_alone(
    step: EnumLabUnitWaitStep, word: EnumLabUnitWaitExit, code: int
) -> None:
    """Neither the step nor the placement changes the code a word gives."""
    said: list[str] = []
    for refusal in (EnumRefusalReason.COULD_NOT_CHECK, EnumRefusalReason.HOST_TABLE):
        outcome = ModelLabUnitPlaceOutcome(
            placement=ModelPlacement(
                decision=EnumPlacementDecision.REFUSED, refusal=refusal, verdicts=[]
            ),
            step=step,
            exit_word=word,
        )
        assert (
            handler_lab_unit_wait_effect.unsent_exit(outcome, said.append, 75, 69)
            == code
        )
    assert len(said) == (0 if word is EnumLabUnitWaitExit.SHOWN else 2)


def test_lab_unit_wait_changes_nothing_else_no_unknown_word_can_be_built() -> None:
    with pytest.raises(ValueError, match="exit_word"):
        ModelLabUnitPlaceOutcome(
            placement=ModelPlacement(
                decision=EnumPlacementDecision.REFUSED, verdicts=[]
            ),
            step=EnumLabUnitWaitStep.END,
            exit_word="another",
        )
