# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Real tickets replayed through the sprint closer, kept as recorded facts and answers (OMN-28273).

Each case holds the facts one lab replay read for a real ticket, with repository names, revisions and people
replaced by aliases, and the answer the closeout decision node gave on them. No case needs git or a network.
A finished ticket was held in that replay because no passing runtime receipt could be read, so it also carries
one constructed receipt (not an observation); with that one fact added the node must answer Done.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, cast

import pytest

from omnimarket.handlers import runtime_proof_close_rules
from omnimarket.models.dod_closeout_sweep import (
    EnumCloseoutAction,
    ModelDodCloseoutDecisionRequest,
)
from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.handler_dod_closeout_sweep import (
    HandlerDodCloseoutSweep,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_sources import (
    LiveSprintCloserSources,
)
from omnimarket.nodes.node_sprint_closer_effect.models import ModelSprintCloserPlan
from tests.nodes.node_sprint_closer_effect import closer_seam

pytestmark = pytest.mark.unit

DATA = Path(__file__).parent / "data" / "closer_real_tickets_omn28273.json"
DONE = EnumCloseoutAction.FLIPPED_DONE.value
UNREAD_FACTS = (
    "excluded_ticket_ids",
    "children",
    "attachment_urls",
    "state_history",
    "pull_requests",
)
Case = dict[str, Any]


def recorded_cases() -> list[Case]:
    return cast(list[Case], json.loads(DATA.read_text(encoding="utf-8"))["cases"])


def node_answer(case: Case, monkeypatch: pytest.MonkeyPatch) -> tuple[str, list[str]]:
    """The decision node's answer on the case's facts; revision containment is the one recorded."""
    recorded = {(sha, rev): answer for sha, rev, answer in case["containment"]}

    class Recorded:
        def __init__(self, repo_path: object) -> None:
            return None

        def contains(self, *, change_sha: str, revision: str) -> bool | None:
            return cast("bool | None", recorded.get((change_sha, revision)))

    monkeypatch.setattr(runtime_proof_close_rules, "GitRevisionContainment", Recorded)
    request = ModelDodCloseoutDecisionRequest.model_validate(case["request"])
    answer = HandlerDodCloseoutSweep().handle(request)
    assert answer.action is not None
    return answer.action.value, list(answer.unmet or [])


def with_receipt(case: Case) -> Case:
    """A finished case's read facts plus its one constructed runtime receipt."""
    added = case["with_receipt"]
    out = copy.deepcopy(case)
    out["request"]["runtime_proof"]["receipts"].append(added["receipt"])
    out["containment"].append(added["containment"])
    out["expected"] = added["expected"]
    return out


def check_replay(cases: list[Case], monkeypatch: pytest.MonkeyPatch) -> None:
    assert len(cases) >= 30, f"only {len(cases)} real tickets"
    assert any(case["finished"] for case in cases), "no finished ticket"
    for case in cases:
        ticket = case["ticket"]
        action, unmet = node_answer(case, monkeypatch)
        expected = case["expected"]
        assert (action, unmet) == (expected["action"], expected["unmet"]), ticket
        if not case["finished"]:
            assert action != DONE, ticket
            continue
        supplied = with_receipt(case)
        action, unmet = node_answer(supplied, monkeypatch)
        assert action == DONE, f"{ticket}: {unmet}"
        assert supplied["expected"] == {"action": action, "unmet": unmet}, ticket


class _RecordedCloseout:
    """The closer's decision seam, answered by the real node on one case's recorded facts."""

    def __init__(self, case: Case, monkeypatch: pytest.MonkeyPatch) -> None:
        self.case = case
        self.monkeypatch = monkeypatch

    def ask(self, **_facts: object) -> Any:
        # Imported here so the file also loads where the closer takes no ruling.
        from omnimarket.nodes.node_sprint_closer_effect.models import (
            ModelCloseoutRuling,
        )

        action, unmet = node_answer(self.case, self.monkeypatch)
        return ModelCloseoutRuling(may_close=action == DONE, missing=tuple(unmet))

    def record(self, ticket_id: str, verdict: object) -> None:
        return None


def closer_sets_done(
    case: Case, state_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> bool:
    """Run the closer over a ticket whose own checks all pass, so only the decision can hold it."""
    tracker = closer_seam.Linear(
        "## Acceptance criteria\n- [ ] AC1: the work runs -- falsifier: uv run pytest tests/test_one.py -q"
    )
    sources = LiveSprintCloserSources(
        linear=closer_seam.linear_client(tracker, state_dir),
        dod=cast(Any, closer_seam.Dod(closer_seam.passing())),
    )
    # Set as an attribute, not passed: a closer that never asks then ignores it and is caught by the result.
    setattr(sources, "closeout", _RecordedCloseout(case, monkeypatch))  # noqa: B010
    plan = ModelSprintCloserPlan.model_validate(
        {
            "project_id": "p",
            "owner_assignees": (closer_seam.OWNER,),
            "actor": "test (none)",
            "dry_run": False,
            "trigger": "test",
        }
    )
    monkeypatch.setenv("ONEX_TICKET_WRITE_ADMITTED_ASSIGNEES", closer_seam.OWNER)
    sources.run_ticket(plan, "OMN-1")
    return "transition" in tracker.writes


def test_closer_real_ticket_replay_node_answers_as_recorded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    check_replay(recorded_cases(), monkeypatch)


def test_closer_real_ticket_replay_closer_sets_done_only_for_finished(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cases = recorded_cases()
    supplied = [with_receipt(case) for case in cases if case["finished"]]
    wrong = [
        case["ticket"]
        for index, case in enumerate([*cases, *supplied])
        if closer_sets_done(case, tmp_path / str(index), monkeypatch)
        != (case["expected"]["action"] == DONE)
    ]
    assert wrong == []


def test_closer_real_ticket_replay_fails_when_a_finished_ticket_is_held(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cases = copy.deepcopy(recorded_cases())
    finished = next(c for c in cases if c["finished"])
    finished["with_receipt"]["expected"]["action"] = "held-gap"
    with pytest.raises(AssertionError):
        check_replay(cases, monkeypatch)


def test_closer_real_ticket_replay_fails_when_an_unread_fact_is_allowed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cases = copy.deepcopy(recorded_cases())
    held = next(
        c for c in cases if any(u.endswith(":unread") for u in c["expected"]["unmet"])
    )
    facts = held["request"]["guard_facts"]
    for name in UNREAD_FACTS:
        if facts.get(name) is None:
            facts[name] = []
    unread_pr_rows = {u for u in held["expected"]["unmet"] if u == "cited-prs:unread"}
    if unread_pr_rows:
        facts["description"] = ""
        facts["attachment_urls"] = []
    with pytest.raises(AssertionError):
        check_replay(cases, monkeypatch)


def test_closer_real_ticket_replay_fails_below_thirty_tickets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(AssertionError):
        check_replay(recorded_cases()[:29], monkeypatch)
