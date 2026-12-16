# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-22965: the sweep reads the actions the ledger already holds, and triages the rest.

A blocked receipt is acted on when the ledger holds, after it, a successor CLAIM on its ticket by
another lane, a hand-off MSG to the landing controller, or a TERMINAL that finished the ticket.
No hand-written rule is needed. A receipt still unacted at the deadline gets one triage row.
"""

from __future__ import annotations

import re
from datetime import timedelta
from pathlib import Path

import yaml

import omnimarket.nodes.node_lane_result_sweep_effect as node_package
from omnimarket.models.model_lane_result_sweep import (
    EnumSweepState,
    ModelLaneResultSweepCommand,
    ModelLaneResultSweepResult,
    ModelReceiptVerdict,
)
from omnimarket.models.model_reading import EnumReadingOutcome, EnumReadingVerdict
from omnimarket.nodes.node_lane_result_sweep_effect.handlers.handler_lane_result_sweep import (
    receipt_of,
)
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    evidence_row_from_text,
)
from tests.nodes.node_lane_result_sweep_effect.lane_result_sweep_support import (
    FACTS,
    OTHER_BLOCKER,
    SINCE,
    SWEEP_AT,
    claim,
    class_key_of,
    handler,
    landing_msg,
    one_pass_handler,
    receipt_key,
    stamp,
    sweep_row,
    terminal,
)

TICKET = "OMN-30001"
RUNNER_CLOSING = "worker on host box-1 ended; the controller reads its result file"


def _command(write: bool = False) -> ModelLaneResultSweepCommand:
    return ModelLaneResultSweepCommand(
        correlation_id="test-corr", since=SINCE, write=write
    )


def _only(result: ModelLaneResultSweepResult) -> ModelReceiptVerdict:
    assert len(result.verdicts) == 1
    return result.verdicts[0]


def _blocked(lane: str = "lane-a", minutes: int = 10, ticket: str = TICKET) -> str:
    return terminal(
        lane,
        SWEEP_AT - timedelta(minutes=minutes),
        "blocked",
        blocker=OTHER_BLOCKER,
        ticket=ticket,
    )


# ---- (1) the actions the ledger already holds ---------------------------------------------


def test_blocked_receipt_with_a_later_successor_claim_reads_acted() -> None:
    claimed = SWEEP_AT - timedelta(minutes=5)
    sweep, ledger = handler([_blocked(), claim("lane-b", claimed, TICKET)])
    result = sweep.handle(_command(write=True))
    verdict = _only(result)
    assert verdict.state is EnumSweepState.ACTED
    assert result.verdict is EnumReadingVerdict.WORKING
    action = [line for line in ledger.lines if "action=lane-result-action" in line]
    assert len(action) == 1
    assert "act=successor-claim" in action[0]
    assert "mode=live" in action[0]
    assert "rule=none" in action[0]
    assert f"cite=lane-b@{stamp(claimed)}" in action[0]
    again = sweep.handle(_command(write=True))
    assert _only(again).state is EnumSweepState.ACTED
    assert len([x for x in ledger.lines if "action=lane-result-action" in x]) == 1


def test_a_claim_that_is_not_a_successor_is_no_action() -> None:
    early = SWEEP_AT - timedelta(minutes=30)
    later = SWEEP_AT - timedelta(minutes=5)
    sweep, _ = handler(
        [
            _blocked(minutes=20),
            claim("lane-b", early, TICKET),  # before the receipt finished
            claim("lane-a", later, TICKET),  # the same lane
            claim("lane-c", later, "OMN-39999"),  # another ticket
        ]
    )
    assert _only(sweep.handle(_command())).state is EnumSweepState.PENDING


def test_blocked_receipt_with_a_hand_off_msg_to_the_landing_controller_reads_acted() -> (
    None
):
    msg_at = SWEEP_AT - timedelta(minutes=5)
    sweep, ledger = handler([_blocked(), landing_msg("lane-b", msg_at, ticket=TICKET)])
    verdict = _only(sweep.handle(_command(write=True)))
    assert verdict.state is EnumSweepState.ACTED
    action = next(x for x in ledger.lines if "action=lane-result-action" in x)
    assert "act=handed-off" in action
    assert f"cite=lane-b@{stamp(msg_at)}" in action


def test_a_hand_off_msg_naming_the_receipts_pr_reads_acted() -> None:
    finished = SWEEP_AT - timedelta(minutes=10)
    sweep, _ = handler(
        [
            terminal(
                "lane-a",
                finished,
                "blocked",
                blocker=OTHER_BLOCKER,
                ticket=TICKET,
                pr="omnimarket#7001",
            ),
            landing_msg(
                "lane-b", SWEEP_AT - timedelta(minutes=5), pr="omnimarket#7001"
            ),
        ]
    )
    assert _only(sweep.handle(_command())).state is EnumSweepState.ACTED


def test_a_msg_to_another_recipient_is_no_action() -> None:
    sweep, _ = handler(
        [
            _blocked(),
            landing_msg(
                "lane-b",
                SWEEP_AT - timedelta(minutes=5),
                ticket=TICKET,
                to="orchestrator",
            ),
        ]
    )
    assert _only(sweep.handle(_command())).state is EnumSweepState.PENDING


def test_blocked_receipt_with_a_later_terminal_done_on_the_ticket_reads_acted() -> None:
    done_at = SWEEP_AT - timedelta(minutes=5)
    sweep, ledger = handler(
        [_blocked(), terminal("lane-b", done_at, "done", ticket=TICKET)]
    )
    verdicts = {v.lane: v for v in sweep.handle(_command(write=True)).verdicts}
    assert verdicts["lane-a"].state is EnumSweepState.ACTED
    action = next(x for x in ledger.lines if "action=lane-result-action" in x)
    assert "act=ticket-done" in action
    assert f"cite=lane-b@{stamp(done_at)}" in action


def test_a_later_terminal_that_is_itself_blocked_is_no_action() -> None:
    sweep, _ = handler([_blocked(minutes=20), _blocked(lane="lane-b", minutes=5)])
    states = {v.lane: v.state for v in sweep.handle(_command()).verdicts}
    assert states["lane-a"] is EnumSweepState.PENDING


# ---- (2) the triage row at the deadline ---------------------------------------------------


def _unacted(lane: str, ticket: str, blocker: str, pr: str = "") -> list[str]:
    finished = SWEEP_AT - timedelta(hours=3)
    return [
        terminal(lane, finished, "blocked", blocker=blocker, ticket=ticket, pr=pr),
        sweep_row(
            SWEEP_AT - timedelta(minutes=61),
            "lane-result-class",
            receipt_key(lane, finished),
            "effective=blocked",
        ),
    ]


def test_blocked_receipt_with_no_action_reads_no_action_at_one_hour_with_one_triage_row() -> (
    None
):
    blocker = "x" * 200
    sweep, ledger = handler(_unacted("lane-a", TICKET, blocker))
    result = sweep.handle(_command(write=True))
    assert _only(result).state is EnumSweepState.NO_ACTION_AT_ONE_HOUR
    assert result.verdict is EnumReadingVerdict.NOT_WORKING
    triage = [x for x in ledger.lines if "action=lane-result-triage" in x]
    assert len(triage) == 1
    assert "receipt_lane=lane-a" in triage[0]
    assert f"ticket={TICKET}" in triage[0]
    assert "outcome=blocked" in triage[0]
    assert f"blocker={'x' * 160}" in triage[0]
    assert "x" * 161 not in triage[0]
    sweep.handle(_command(write=True))
    assert len([x for x in ledger.lines if "action=lane-result-triage" in x]) == 1


def test_a_receipt_inside_the_hour_gets_no_triage_row() -> None:
    sweep, ledger = handler([_blocked()])
    sweep.handle(_command(write=True))
    assert not any("action=lane-result-triage" in x for x in ledger.lines)


def test_triage_rows_are_bounded_by_max_open_triage_and_the_reading_names_count_and_lanes() -> (
    None
):
    assert FACTS["configuration"]["max_open_triage"] == 4
    lines: list[str] = []
    for index in range(6):
        lines += _unacted(f"lane-{index}", f"OMN-3010{index}", OTHER_BLOCKER)
    sweep, ledger = handler(lines)
    result = sweep.handle(_command(write=True))
    triage = [x for x in ledger.lines if "action=lane-result-triage" in x]
    assert len(triage) == 4
    reading = next(x for x in ledger.lines if "action=lane-result-reading" in x)
    assert "triage=4" in reading
    assert "triage_lanes=lane-0,lane-1,lane-2,lane-3" in reading
    assert "triage_over=2" in reading
    assert len(result.verdicts) == 6
    # The next sweep adds none while four stay open.
    sweep.handle(_command(write=True))
    assert len([x for x in ledger.lines if "action=lane-result-triage" in x]) == 4


# ---- (3) the error text and the key -------------------------------------------------------


def _receipt_text(line: str) -> str:
    row = evidence_row_from_text(line)
    assert row is not None
    receipt = receipt_of(row)
    assert receipt is not None
    return receipt.error_text


def test_runner_boilerplate_gives_the_lane_prose_key() -> None:
    prose = "the pushed branch was refused by the release identity check"
    line = terminal(
        "lane-a",
        SWEEP_AT,
        "blocked",
        reason=prose,
        closing=RUNNER_CLOSING,
        ticket=TICKET,
    )
    assert _receipt_text(line) == prose
    assert class_key_of(_receipt_text(line)) == class_key_of(prose)
    assert class_key_of(_receipt_text(line)) != class_key_of(RUNNER_CLOSING)


def test_the_blocker_cell_comes_before_the_lane_prose() -> None:
    line = terminal(
        "lane-a",
        SWEEP_AT,
        "blocked",
        blocker="blocker text",
        reason="reason text",
        closing=RUNNER_CLOSING,
    )
    assert _receipt_text(line) == "blocker text"


def test_a_lane_closing_text_that_is_not_runner_boilerplate_is_kept() -> None:
    line = terminal("lane-a", SWEEP_AT, "failed", closing="could not reach the broker")
    assert _receipt_text(line) == "could not reach the broker"


def test_boilerplate_only_receipts_share_one_text_not_one_per_lane_and_host() -> None:
    closings = [
        ("lane-a", "worker on host box-1 ended; the controller reads its result file"),
        ("lane-b", "worker on host box-2 ended; the controller reads its result file"),
        ("lane-c", "cause lease released; the controller reads its result file"),
    ]
    texts = {
        _receipt_text(
            terminal(lane, SWEEP_AT, "blocked", result="blocked", closing=closing)
        )
        for lane, closing in closings
    }
    assert texts == {"result blocked"}


def test_lane_names_and_paths_are_stripped_so_equal_causes_share_a_key() -> None:
    one = (
        "q-5wsweepacted-0520c could not write /data/omninode/omni_worktrees/OMN-1/x.py"
    )
    two = "landing-L61849 could not write /mnt/vol/work/other/y.py"
    assert class_key_of(one) == class_key_of(two)
    assert class_key_of(one) != class_key_of("could not read the broker")


def test_the_example_overlay_strips_lane_names_and_paths() -> None:
    document = yaml.safe_load(
        (Path(node_package.__file__).parent / "overlay.example.yaml").read_text()
    )
    configuration = document["normalizer_facts"]["configuration"]
    stages = {stage["name"]: stage for stage in configuration["strip_stages"]}
    assert stages["lanes"]["kind"] == "lanes"
    assert re.search(stages["paths"]["pattern"], "see /data/omninode/x.py now")
    assert any(
        re.search(pattern, "q-5wsweepacted-0520c")
        for pattern in configuration["lane_name_patterns"]
    )


# ---- (4) evidence is keyed by pull request, then by an unshared ticket (OMN-22965) --------

UMBRELLA = "OMN-19998"
PR_ONE = "omnimarket#7001"
PR_TWO = "omnimarket#7002"


def test_two_landing_receipts_on_one_ticket_are_told_apart_by_pull_request() -> None:
    lines = [
        *_unacted("landing-L1", UMBRELLA, OTHER_BLOCKER, pr=PR_ONE),
        *_unacted("landing-L2", UMBRELLA, OTHER_BLOCKER, pr=PR_TWO),
        claim("landing-L3", SWEEP_AT - timedelta(minutes=30), UMBRELLA, pr=PR_ONE),
    ]
    sweep, ledger = handler(lines)
    result = sweep.handle(_command(write=True))
    by_lane = {v.lane: v for v in result.verdicts}
    assert by_lane["landing-L1"].state is EnumSweepState.ACTED
    assert by_lane["landing-L1"].act == "successor-claim"
    assert by_lane["landing-L2"].state is EnumSweepState.NO_ACTION_AT_ONE_HOUR
    triage = [x for x in ledger.lines if "action=lane-result-triage" in x]
    assert len(triage) == 1
    assert "receipt_lane=landing-L2" in triage[0]


def test_a_receipt_names_its_pull_request_in_the_handed_off_cell() -> None:
    finished = SWEEP_AT - timedelta(hours=3)
    lines = [
        terminal(
            "lane-a",
            finished,
            "blocked",
            blocker=OTHER_BLOCKER,
            ticket=UMBRELLA,
            handed_off=PR_ONE,
        ),
        landing_msg(
            "lane-b", SWEEP_AT - timedelta(minutes=30), ticket=UMBRELLA, pr=PR_TWO
        ),
    ]
    sweep, _ = handler(lines)
    assert _only(sweep.handle(_command())).state is EnumSweepState.UNCLASSIFIED_LATE
    lines.append(
        landing_msg(
            "lane-c", SWEEP_AT - timedelta(minutes=20), ticket=UMBRELLA, pr=PR_ONE
        )
    )
    sweep, _ = handler(lines)
    assert _only(sweep.handle(_command())).state is EnumSweepState.ACTED


def test_a_receipt_with_no_pr_takes_the_pr_of_its_own_lanes_claim() -> None:
    finished = SWEEP_AT - timedelta(hours=3)
    own = [
        claim("lane-a", finished - timedelta(hours=1), UMBRELLA, pr=PR_ONE),
        terminal("lane-a", finished, "blocked", blocker=OTHER_BLOCKER, ticket=UMBRELLA),
    ]
    other = claim("lane-b", SWEEP_AT - timedelta(minutes=30), UMBRELLA, pr=PR_TWO)
    sweep, _ = handler([*own, other])
    assert _only(sweep.handle(_command())).state is EnumSweepState.UNCLASSIFIED_LATE
    same = claim("lane-c", SWEEP_AT - timedelta(minutes=20), UMBRELLA, pr=PR_ONE)
    sweep, _ = handler([*own, other, same])
    assert _only(sweep.handle(_command())).state is EnumSweepState.ACTED


def test_a_ticket_shared_by_two_pull_requests_gives_no_ticket_evidence() -> None:
    lines = [
        terminal(
            "lane-a",
            SWEEP_AT - timedelta(hours=3),
            "blocked",
            blocker=OTHER_BLOCKER,
            ticket=UMBRELLA,
        ),
        terminal(
            "lane-b",
            SWEEP_AT - timedelta(hours=3),
            "blocked",
            blocker=OTHER_BLOCKER,
            ticket=UMBRELLA,
            pr=PR_ONE,
        ),
        terminal(
            "lane-c",
            SWEEP_AT - timedelta(hours=3),
            "blocked",
            blocker=OTHER_BLOCKER,
            ticket=UMBRELLA,
            pr=PR_TWO,
        ),
        terminal(
            "lane-d",
            SWEEP_AT - timedelta(hours=3),
            "blocked",
            blocker=OTHER_BLOCKER,
            ticket="OMN-30009",
        ),
        claim("lane-x", SWEEP_AT - timedelta(minutes=30), UMBRELLA),
        claim("lane-y", SWEEP_AT - timedelta(minutes=30), "OMN-30009"),
    ]
    sweep, _ = handler(lines)
    states = {v.lane: v.state for v in sweep.handle(_command()).verdicts}
    assert states["lane-a"] is EnumSweepState.UNCLASSIFIED_LATE
    assert states["lane-d"] is EnumSweepState.ACTED


# ---- (5) one read pass, and the previous reading's lanes when it fails --------------------

PASS_ERROR = "read-command-failed:TimeoutExpired"


def test_the_sweep_reads_in_one_pass() -> None:
    sweep, ledger = one_pass_handler([_blocked()])
    sweep.handle(_command())
    assert ledger.passes == 1


def test_a_source_whose_single_pass_fails_reads_source_unreadable_with_one_error() -> (
    None
):
    sweep, ledger = one_pass_handler([_blocked()])
    ledger.fail_pass = PASS_ERROR
    result = sweep.handle(_command())
    assert result.outcome is EnumReadingOutcome.SOURCE_UNREADABLE
    assert result.verdict is EnumReadingVerdict.NOT_WORKING
    assert result.reasons == (f"ledger-unreadable:{PASS_ERROR}",)
    assert ledger.passes == 1


def test_a_failed_pass_keeps_naming_the_lanes_of_the_previous_reading() -> None:
    lines = [
        *_unacted("lane-a", "OMN-30001", OTHER_BLOCKER),
        *_unacted("lane-b", "OMN-30002", OTHER_BLOCKER),
    ]
    sweep, ledger = one_pass_handler(lines)
    good = sweep.handle(_command())
    assert {v.lane for v in good.verdicts if v.state.fails} == {"lane-a", "lane-b"}
    ledger.fail_pass = PASS_ERROR
    bad = sweep.handle(_command(write=True))
    assert bad.outcome is EnumReadingOutcome.SOURCE_UNREADABLE
    assert bad.reasons == (f"ledger-unreadable:{PASS_ERROR}",)
    assert {v.lane for v in bad.verdicts if v.state.fails} == {"lane-a", "lane-b"}
    ledger.fail_pass = None
    assert len(sweep.handle(_command()).verdicts) == 2
