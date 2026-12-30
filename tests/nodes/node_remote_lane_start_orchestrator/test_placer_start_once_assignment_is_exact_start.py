# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A start that belongs to an assignment starts only exactly that assignment (OMN-28588 AC2)."""

from __future__ import annotations

from datetime import timedelta
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_remote_lane_start_orchestrator.tests.lane_start_fixtures import (
    T0,
    settings,
)
from tests.nodes.node_remote_lane_start_orchestrator.placer_start_builders import (
    BRIEF,
    CONFLICT_WORDS,
    LANE,
    LEASE_END,
    MICRO,
    SHA,
    Start,
    assert_refused,
    cell_values,
    claim_line,
    facts,
    identity_digest,
    request,
    run_id,
    run_identity,
    sha256,
    unassigned,
)

pytestmark = pytest.mark.unit

ALL_PHASES = {
    "steps": [
        {"step": name, "phase": phase, "fatal": fatal, "timeout_seconds": 5}
        for name, phase, fatal in (
            ("resolve_registry_root", "before_engine", True),
            ("stop_lane_guard", "before_close", False),
            ("retain_run_artifacts", "after_close", False),
        )
    ]
}

PARTS = ("repository", "commit", "brief_digest", "ticket", "arm", "criteria", "host")
OTHER = {
    "repository": "other-org/omnimarket",
    "commit": "d" * 40,
    "brief_digest": "e" * 64,
    "ticket": "OMN-1",
    "arm": "control",
    "criteria": ["AC3"],
}


def with_facts(**changes: Any) -> Any:
    return request(run=run_identity(facts=facts(**changes)))


def test_an_exact_assignment_starts_once_and_marks_the_claim(tmp_path: Path) -> None:
    start = Start(tmp_path)
    run = run_identity()
    result = start(request(run=run))
    assert result.outcome.value == "ended", result.lines
    assert start.engines() == 1
    (claim,) = start.rows("CLAIM")
    assert cell_values(claim, "assignment") == [identity_digest(run)]
    assert cell_values(claim, "run") == [run_id(run)]
    assert len(start.rows("TERMINAL")) == 1
    assert start.sink.written[-1].final is True
    assert start.transport.argvs[0][2] == BRIEF


@pytest.mark.parametrize("part", PARTS)
def test_a_missing_part_is_named(tmp_path: Path, part: str) -> None:
    start = Start(tmp_path)
    assert_refused(start, start(with_facts(**{part: None})), part)


@pytest.mark.parametrize(("first", "later"), list(pairwise(PARTS)))
def test_of_two_missing_parts_the_earlier_is_named(
    tmp_path: Path, first: str, later: str
) -> None:
    start = Start(tmp_path)
    assert_refused(start, start(with_facts(**{first: None, later: None})), first)


def test_no_facts_names_the_repository_and_no_lease_end_names_it(
    tmp_path: Path,
) -> None:
    start = Start(tmp_path)
    assert_refused(start, start(request(run=run_identity(facts=None))), "repository")
    assert_refused(start, start(request(lease_ends_at=None)), "lease_ends_at")


@pytest.mark.parametrize(
    "bare", ["omnimarket", "example-org/..", "a/b/c", "/omnimarket"]
)
def test_a_repository_that_is_not_owner_and_name_is_missing(
    tmp_path: Path, bare: str
) -> None:
    start = Start(tmp_path)
    assert_refused(start, start(with_facts(repository=bare)), "repository")


@pytest.mark.parametrize("part", list(OTHER))
def test_an_unequal_part_is_named(tmp_path: Path, part: str) -> None:
    start = Start(tmp_path)
    assert_refused(start, start(with_facts(**{part: OTHER[part]})), part)


def test_the_same_name_and_commit_under_another_owner_is_refused(
    tmp_path: Path,
) -> None:
    start = Start(tmp_path)
    assert_refused(start, start(request(owner="other-org")), "repository")


def test_arm_and_criteria_come_from_the_brief_and_not_from_the_assignment(
    tmp_path: Path,
) -> None:
    for name, brief in (
        ("arm", "proves: AC2\n"),
        ("criteria", BRIEF.replace("proves: AC2", "")),
    ):
        start = Start(tmp_path)
        assert_refused(start, start(request(brief=brief)), name)


def test_an_unequal_attempt_is_named(tmp_path: Path) -> None:
    start = Start(tmp_path)
    assert_refused(start, start(request(attempt=2)), "attempt")


def test_repository_is_named_before_criteria_the_brief_lacks(tmp_path: Path) -> None:
    brief = BRIEF.replace("proves: AC2", "")
    start = Start(tmp_path)
    assert_refused(start, start(request(brief=brief, owner="other-org")), "repository")


def test_one_changed_byte_of_the_brief_is_refused(tmp_path: Path) -> None:
    start = Start(tmp_path)
    assert_refused(
        start,
        start(request(run=run_identity(BRIEF), brief=BRIEF + " ")),
        "brief_digest",
    )


def test_a_brief_with_a_nul_reaches_neither_claim_nor_engine(tmp_path: Path) -> None:
    start = Start(tmp_path)
    assert_refused(start, start(request(brief=BRIEF + "\x00")), "brief_digest")


@pytest.mark.parametrize(
    "argv",
    [
        ["claude", "-p"],
        ["claude", "-p", "{brief:.8}"],
        ["claude", "-p", "{brief!r}"],
        ["claude", "-p", "text {brief}"],
        ["claude", "{brief}", "{brief}"],
        ["claude", "-p", BRIEF],
        ["claude", "{brief}", "{brief.missing}"],
    ],
)
def test_the_brief_needs_exactly_one_whole_place(
    tmp_path: Path, argv: list[str]
) -> None:
    unloadable = settings().model_copy(update={"engine_argv": tuple(argv)})
    start = Start(tmp_path, settings_object=unloadable)
    assert_refused(start, start(request()), "brief_digest")


def test_two_different_whole_templates_both_hand_the_brief_unchanged(
    tmp_path: Path,
) -> None:
    for index, argv in enumerate(
        (["run", "{brief}"], ["run", "--model={model}", "{brief}"])
    ):
        folder = tmp_path / str(index)
        folder.mkdir()
        start = Start(folder, cfg={"engine_argv": argv})
        start(request())
        assert start.engines() == 1
        assert start.transport.argvs[0][-1] == BRIEF


@pytest.mark.parametrize("given_side", ["assignment", "brief"])
def test_criteria_are_compared_without_order_and_doubles(
    tmp_path: Path, given_side: str
) -> None:
    brief = BRIEF.replace("proves: AC2", "proves: AC2, AC3")
    wanted = ["AC3", "AC2", "AC3"]
    if given_side == "brief":
        brief, wanted = (
            BRIEF.replace("proves: AC2", "proves: AC3, AC2\nproves: AC2"),
            ["AC2", "AC3"],
        )
    run = run_identity(brief, facts=facts(brief, criteria=wanted))
    start = Start(tmp_path)
    result = start(request(run=run, brief=brief))
    assert result.outcome.value == "ended", result.lines
    (claim,) = start.rows("CLAIM")
    assert cell_values(claim, "assignment") == [identity_digest(run)]


@pytest.mark.parametrize(
    ("offset", "starts"), [(-MICRO, True), (timedelta(0), False), (MICRO, False)]
)
def test_the_lease_end_itself_is_over(
    tmp_path: Path, offset: timedelta, starts: bool
) -> None:
    start = Start(tmp_path)
    start.clock.now = LEASE_END + offset
    result = start(request())
    if starts:
        assert start.engines() == 1, result.lines
    else:
        assert_refused(start, result, "lease_ends_at")


def test_a_lease_that_ends_during_the_placement_draws_no_login(tmp_path: Path) -> None:
    start = Start(tmp_path)
    start.on_pool = lambda: setattr(start.clock, "now", LEASE_END)
    assert_refused(start, start(request()), "lease_ends_at")
    assert start.draws() == 0


def test_a_lease_that_ends_during_the_login_draw_is_seen_before_the_claim(
    tmp_path: Path,
) -> None:
    start = Start(tmp_path)
    start.on_draw = lambda: setattr(start.clock, "now", LEASE_END)
    assert_refused(start, start(request()), "lease_ends_at")
    assert start.draws() == 1


@pytest.mark.parametrize(
    ("changes", "now", "field"),
    [
        ({}, T0, "host"),
        ({"attempt": 2}, T0, "attempt"),
        ({}, LEASE_END, "lease_ends_at"),
    ],
)
def test_the_host_is_named_only_when_all_before_it_fits(
    tmp_path: Path, changes: dict[str, Any], now: Any, field: str
) -> None:
    start = Start(tmp_path)
    start.clock.now = now
    run = run_identity(facts=facts(host="host-b"))
    assert_refused(start, start(request(run=run, **changes)), field)
    assert start.draws() == 0


def test_over_between_append_and_answer_closes_without_engine(tmp_path: Path) -> None:
    start = Start(tmp_path, cfg={"provisioning": ALL_PHASES})

    def late(kind: str) -> None:
        if kind == "CLAIM":
            start.clock.now = LEASE_END

    start.executor.before = late
    result = start(request())
    assert start.engines() == 0
    assert [c for c in start.host_calls() if not c.startswith("host:draw_login")] == []
    assert start.draws() == 1
    (closing,) = start.rows("TERMINAL")
    assert "lease" in closing
    assert (
        f"worktree=kept:/runs/{run_id(run_identity())}/omnimarket:pre-launch-no-cleanup"
        in closing
    )
    assert result.receipt.final is True
    assert result.exit_code != 0


def test_a_refused_closing_row_leaves_the_receipt_not_final(tmp_path: Path) -> None:
    start = Start(tmp_path)
    start.executor.before = lambda _kind: setattr(start.clock, "now", LEASE_END)
    start.executor.refuse_kinds = {"TERMINAL"}
    result = start(request())
    assert start.engines() == 0
    assert result.receipt.final is False
    assert result.exit_code != 0


def test_a_lease_that_ends_after_the_accepted_claim_does_not_stop_the_engine(
    tmp_path: Path,
) -> None:
    start = Start(tmp_path)
    start.transport.on_prepare = lambda: setattr(start.clock, "now", LEASE_END + MICRO)
    result = start(request())
    assert start.engines() == 1, result.lines


@pytest.mark.parametrize("answer", [None, "", "/runs/asn-other/omnimarket"])
def test_a_preparation_without_the_runs_own_folder_starts_no_engine(
    tmp_path: Path, answer: str | None
) -> None:
    start = Start(tmp_path)
    start.transport.answer = lambda _run, _repo: answer
    result = start(request())
    assert start.engines() == 0, result.lines
    assert len(start.rows("TERMINAL")) == 1
    assert result.outcome.value == "start-failed"


def test_the_same_request_twice_leaves_one_claim(tmp_path: Path) -> None:
    start = Start(tmp_path)
    start(request())
    before = [r.model_dump() for r in start.sink.written]
    again = start(request())
    assert again.outcome.value == "already-claimed", again.lines
    assert len(start.rows("CLAIM")) == 1
    assert start.engines() == 1
    assert [r.model_dump() for r in start.sink.written] == before


@pytest.mark.parametrize(
    "stored",
    [
        claim_line(["f" * 64]),
        claim_line([]),
        claim_line([identity_digest(run_identity()), "f" * 64]),
        claim_line([identity_digest(run_identity())] * 2),
        claim_line([identity_digest(run_identity())], kind="STATUS"),
        claim_line([identity_digest(run_identity())]) + f" | lane={LANE}",
    ],
)
def test_a_stored_row_that_is_not_our_claim_is_a_conflict(
    tmp_path: Path, stored: str
) -> None:
    start = Start(tmp_path)
    start.ledger_path.write_text(stored + "\n", encoding="utf-8")
    result = start(request())
    assert result.outcome.value == "claim-refused", result.lines
    assert any(CONFLICT_WORDS in line for line in result.lines)
    assert start.host_calls() == []
    assert len(start.rows()) == 1
    assert start.sink.written == []


@pytest.mark.parametrize(
    "change",
    [
        {"repository": "other-org/omnimarket"},
        {"commit": "d" * 40},
        {"brief_digest": "e" * 64},
        {"ticket": "OMN-1"},
        {"arm": "control"},
        {"criteria": ["AC3"]},
        {"host": "host-b"},
    ],
)
def test_the_digest_covers_every_fact(tmp_path: Path, change: dict[str, Any]) -> None:
    start = Start(tmp_path)
    other = identity_digest(run_identity(facts=facts(**change)))
    start.ledger_path.write_text(claim_line([other]) + "\n", encoding="utf-8")
    result = start(request())
    assert result.outcome.value == "claim-refused", result.lines


@pytest.mark.parametrize("grant", ["grant-2", "grant-1 "])
def test_another_grant_winning_between_lookup_and_append_changes_nothing(
    tmp_path: Path, grant: str
) -> None:
    start = Start(tmp_path)
    winner = claim_line([identity_digest(run_identity(grant_id=grant))])
    start.on_draw = lambda: start.append_line(winner)
    result = start(request())
    assert result.outcome.value == "claim-refused", result.lines
    assert start.engines() == 0
    assert start.sink.written == []


def test_a_refused_append_without_a_row_is_the_ledgers_own_refusal(
    tmp_path: Path,
) -> None:
    start = Start(tmp_path)
    start.executor.refuse_kinds = {"CLAIM"}
    result = start(request())
    assert result.outcome.value == "claim-refused", result.lines
    assert not any(CONFLICT_WORDS in line for line in result.lines)
    assert any("grammar" in line for line in result.lines)
    assert start.sink.written == []


def test_the_run_id_of_an_assigned_start_is_not_chosen(tmp_path: Path) -> None:
    start = Start(tmp_path)
    assert_refused(start, start(request(run_id="rlane-chosen-1")), "assignment")


@pytest.mark.parametrize("chosen", ["asn-x-1", "ASN-x-1", "Asn-x"])
def test_an_unassigned_start_with_the_reserved_run_id_touches_nothing(
    tmp_path: Path, chosen: str
) -> None:
    start = Start(tmp_path)
    result = start(unassigned(run_id=chosen))
    assert result.exit_code != 0
    assert start.pool.reads == []
    assert start.host_calls() == []
    assert start.rows() == []
    assert start.sink.written == []


def test_no_assignment_is_the_start_of_today(tmp_path: Path) -> None:
    start = Start(tmp_path)
    result = start(unassigned(sha=SHA))
    assert result.outcome.value == "ended", result.lines
    (claim,) = start.rows("CLAIM")
    assert cell_values(claim, "assignment") == []
    assert start.engines() == 1
    assert "refused_field" not in result.model_dump()


@pytest.mark.parametrize(
    "changes",
    [
        {"parent": f"x | assignment={'f' * 64}"},
        {"escalation_reason": "a\nb"},
        {"model": "sonnet | lane=other"},
    ],
)
def test_a_value_with_a_separator_is_refused_before_the_append(
    tmp_path: Path, changes: dict[str, str]
) -> None:
    start = Start(tmp_path)
    result = start(request(**changes))
    assert result.exit_code != 0
    assert start.rows() == []
    assert start.engines() == 0


@pytest.mark.parametrize("key", ["req", "lane", "ticket", "run", "assignment"])
def test_a_second_identity_cell_in_the_free_text_is_refused_before_the_append(
    tmp_path: Path, key: str
) -> None:
    start = Start(tmp_path, cfg={"claim_text": f"{key}=other"})
    result = start(request())
    assert result.exit_code != 0
    assert [r for r in start.executor.attempts if " | CLAIM | " in r] == []
    assert start.engines() == 0


def test_observe_answers_eligibility_only(tmp_path: Path) -> None:
    start = Start(tmp_path, cfg={"start_mode": "observe"})
    start.append_line(claim_line(["f" * 64]))
    run = run_identity()
    result = start(request(run=run))
    assert result.outcome.value == "observed", result.lines
    assert f"assignment={identity_digest(run)}" in result.observed.claim_cells
    assert any("the ledger was not read" in line for line in result.lines)
    assert start.host_calls() == []
    assert len(start.rows()) == 1


@pytest.mark.parametrize(
    ("run", "field"),
    [
        (run_identity(facts=facts(commit="d" * 40)), "commit"),
        (run_identity(facts=facts(host="host-b")), "host"),
    ],
)
def test_observe_refuses_what_a_start_would_refuse(
    tmp_path: Path, run: dict[str, Any], field: str
) -> None:
    start = Start(tmp_path, cfg={"start_mode": "observe"})
    result = start(request(run=run))
    assert result.refused_field == field, result.lines
    assert result.observed is None


def test_observe_refuses_a_malformed_claim_as_act_does(tmp_path: Path) -> None:
    start = Start(tmp_path, cfg={"start_mode": "observe"})
    result = start(request(parent="x | lane=other"))
    assert result.exit_code != 0
    assert result.observed is None
    assert not any("Do one thing" in line for line in result.lines)


@pytest.mark.parametrize("part", ["send_number", "attempt", "revision", "lease_number"])
@pytest.mark.parametrize("wrong", [True, "1", 1.0])
def test_a_mapping_with_another_json_type_is_refused_before_conversion(
    part: str, wrong: Any
) -> None:
    with pytest.raises(ValueError, match="assignment"):
        request(run=run_identity(**{part: wrong}))


@pytest.mark.parametrize("wrong", [True, "1", 1.0])
def test_an_attempt_of_another_type_on_an_assigned_request_is_refused(
    wrong: Any,
) -> None:
    with pytest.raises(ValueError, match="assignment"):
        request(attempt=wrong)


def test_the_lease_is_never_lengthened_and_the_reported_criteria_stay_as_given(
    tmp_path: Path,
) -> None:
    brief = BRIEF.replace("proves: AC2", "proves: AC2, AC3")
    run = run_identity(brief, facts=facts(brief, criteria=["AC3", "AC2"]))
    wanted = request(run=run, brief=brief)
    Start(tmp_path)(wanted)
    assert wanted.assignment.run.facts.criteria == ("AC3", "AC2")
    assert wanted.assignment.lease_ends_at == LEASE_END


def test_the_brief_that_reaches_the_engine_is_the_one_that_was_digested(
    tmp_path: Path,
) -> None:
    brief = BRIEF.replace("\n", "\r\n")
    start = Start(tmp_path)
    start(request(brief=brief))
    assert sha256(start.transport.argvs[0][2]) == sha256(brief)


def test_a_provisioned_start_runs_every_phase(tmp_path: Path) -> None:
    start = Start(tmp_path, cfg={"provisioning": ALL_PHASES})
    start(request())
    assert any(c.startswith("host:resolve_registry_root") for c in start.calls)
    assert start.engines() == 1
