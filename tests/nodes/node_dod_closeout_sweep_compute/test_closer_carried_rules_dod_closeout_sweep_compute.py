# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The retired closer's refusals carried into the closeout decision (OMN-28270).

Every case drives a ticket the verifier passes in full, then changes one fact. A request
field the model does not declare is dropped, so before the rules existed each case ran the
real decision and was let through.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.models.dod_closeout_sweep import ModelDodCloseoutDecisionRequest
from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_ticket_rules import (
    STATE_MODEL,
)
from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.handler_dod_closeout_sweep import (
    HandlerDodCloseoutSweep,
)

pytestmark = pytest.mark.unit

DATE = "2026-12-24"
TICKET = "OMN-90001"
REPO = "OmniNode-ai/omnimarket"
CLOSER = "closer-actor"
PROOF: dict[str, Any] = {}
COUNTS = {
    "total_checks": 2,
    "verified_count": 2,
    "failed_count": 0,
    "non_probative_count": 0,
    "behavior_proving_count": 1,
}


def clear_facts(**overrides: Any) -> dict[str, Any]:
    facts: dict[str, Any] = {
        "excluded_ticket_ids": [],
        "children": [],
        "description": "",
        "attachment_urls": [],
        "pull_requests": [],
        "state_history": [],
        "closer_actor_id": CLOSER,
    }
    facts.update(overrides)
    return facts


def _request(payload: dict[str, Any]) -> ModelDodCloseoutDecisionRequest:
    known = ModelDodCloseoutDecisionRequest.model_fields
    return ModelDodCloseoutDecisionRequest.model_validate(
        {k: v for k, v in payload.items() if k in known}
    )


def flip(facts: dict[str, Any] | None, **overrides: Any) -> Any:
    payload: dict[str, Any] = {
        "kind": "flip_decision",
        "date": DATE,
        "ticket_id": TICKET,
        "all_prs_merged": True,
        "criteria": ["AC1"],
        "bound_criteria": ["AC1"],
        **COUNTS,
        "runtime_proof": _proof(),
        "guard_facts": facts,
        **overrides,
    }
    return HandlerDodCloseoutSweep().handle(_request(payload))


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        env=scrub_git_location_env(os.environ),
    ).stdout.strip()


@pytest.fixture(scope="module", autouse=True)
def _runtime_proof(tmp_path_factory: pytest.TempPathFactory) -> None:
    """A change and a receipt whose revision holds it, so only the carried rules can hold."""
    root = tmp_path_factory.mktemp("proof")
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "t@example.invalid")
    _git(root, "config", "user.name", "t")
    (root / "f").write_text("1")
    _git(root, "add", "f")
    _git(root, "commit", "-q", "-m", "change")
    change = _git(root, "rev-parse", "HEAD")
    PROOF.update(
        {
            "ticket_id": TICKET,
            "change_merged": True,
            "change_sha": change,
            "repo_path": str(root),
            "receipts": [
                {"kind": "lab_pass", "passed": True, "revision": change, "host": "lab"}
            ],
        }
    )


def _proof() -> dict[str, Any]:
    return dict(PROOF)


def held(result: Any, code: str) -> None:
    assert str(result.action) == "held-gap", f"let through: {result.action}"
    assert code in result.unmet, result.unmet


def _pr(number: int, state: str, merged_at: str = "") -> dict[str, Any]:
    return {"repo": REPO, "number": number, "state": state, "merged_at": merged_at}


def _change(at: str, before: str, after: str, actor: str) -> dict[str, Any]:
    return {"at": at, "from_type": before, "to_type": after, "actor_id": actor}


REOPENED = [
    _change("2026-12-01T00:00:00Z", "started", "completed", CLOSER),
    _change("2026-12-02T00:00:00Z", "completed", "started", "a-person"),
]


def test_control_a_ticket_with_every_fact_clear_is_closed() -> None:
    result = flip(clear_facts())
    assert str(result.action) == "flipped-done", result.unmet


@pytest.mark.parametrize(
    ("children", "code"),
    [
        ([{"ticket_id": "OMN-90002", "state_type": "started"}], "children:open"),
        (None, "children:unread"),
    ],
)
def test_open_children_hold_the_parent(children: Any, code: str) -> None:
    held(flip(clear_facts(children=children)), code)


def test_open_children_that_are_all_finished_do_not_hold() -> None:
    done = [
        {"ticket_id": "OMN-90002", "state_type": "completed"},
        {"ticket_id": "OMN-90003", "state_type": "canceled"},
    ]
    assert str(flip(clear_facts(children=done)).action) == "flipped-done"


@pytest.mark.parametrize(
    ("facts", "code"),
    [
        (
            {"description": f"{REPO}#7", "pull_requests": [_pr(7, "open")]},
            "cited-prs:open",
        ),
        (
            {"description": f"{REPO}#7", "pull_requests": [_pr(7, "closed")]},
            "cited-prs:closed-unmerged",
        ),
        (
            {
                "attachment_urls": [f"https://github.com/{REPO}/pull/7"],
                "pull_requests": [],
            },
            "cited-prs:unread",
        ),
        ({"attachment_urls": None}, "cited-prs:unread"),
        ({"description": None}, "cited-prs:unread"),
        ({"description": f"{REPO}#7", "pull_requests": None}, "cited-prs:unread"),
        ({"description": "landed in PR #7"}, "cited-prs:unresolvable"),
        (
            {"description": " ".join(f"{REPO}#{n}" for n in range(1, 27))},
            "cited-prs:over-limit",
        ),
        (
            {
                "description": f"{REPO}#7 superseded by {REPO}#8",
                "pull_requests": [_pr(7, "closed"), _pr(8, "open")],
            },
            "cited-prs:open",
        ),
    ],
)
def test_cited_pull_requests_not_merged_hold(facts: dict[str, Any], code: str) -> None:
    held(flip(clear_facts(**facts)), code)


@pytest.mark.parametrize(
    "facts",
    [
        {"description": f"{REPO}#7", "pull_requests": [_pr(7, "merged")]},
        {
            "description": f"{REPO}#7 superseded by {REPO}#8",
            "pull_requests": [_pr(7, "closed"), _pr(8, "merged")],
        },
        {"description": "evidence OmniNode-ai/onex_change_control#5"},
    ],
)
def test_cited_pull_requests_merged_or_replaced_do_not_hold(
    facts: dict[str, Any],
) -> None:
    assert str(flip(clear_facts(**facts)).action) == "flipped-done"


@pytest.mark.parametrize(
    ("facts", "code"),
    [
        (
            {"state_history": REOPENED, "reopened_verdict": dict(COUNTS)},
            "reopened:unchanged",
        ),
        ({"state_history": REOPENED}, "reopened:verdict-unread"),
        ({"state_history": None}, "history:unread"),
        (
            {"state_history": REOPENED, "closer_actor_id": ""},
            "history:closer-unread",
        ),
    ],
)
def test_reopened_ticket_holds(facts: dict[str, Any], code: str) -> None:
    held(flip(clear_facts(**facts)), code)


def test_reopened_ticket_closes_on_a_different_verdict() -> None:
    before = dict(COUNTS, verified_count=1, total_checks=1)
    result = flip(clear_facts(state_history=REOPENED, reopened_verdict=before))
    assert str(result.action) == "flipped-done", result.unmet


def test_reopened_ticket_a_person_closed_is_not_held() -> None:
    history = [
        _change("2026-12-01T00:00:00Z", "started", "completed", "a-person"),
        _change("2026-12-02T00:00:00Z", "completed", "started", "a-person"),
    ]
    assert str(flip(clear_facts(state_history=history)).action) == "flipped-done"


@pytest.mark.parametrize(
    ("merged_at", "action"),
    [("2026-12-03T00:00:00Z", "flipped-done"), ("2026-11-30T00:00:00Z", "held-gap")],
)
def test_reopened_ticket_is_released_only_by_proof_after_the_revert(
    merged_at: str, action: str
) -> None:
    facts = clear_facts(
        state_history=REOPENED,
        description=f"{REPO}#7",
        pull_requests=[_pr(7, "merged", merged_at)],
    )
    assert str(flip(facts).action) == action


@pytest.mark.parametrize(
    ("excluded", "code"),
    [([" omn-90001 "], "exclusion:listed"), (None, "exclusion:unread")],
)
def test_exclusion_list_refuses_before_any_evidence(excluded: Any, code: str) -> None:
    result = flip(clear_facts(excluded_ticket_ids=excluded), all_prs_merged=False)
    held(result, code)
    assert result.unmet == [code], "evidence was judged for an excluded ticket"


def _decide(facts: dict[str, Any] | None) -> Any:
    payload: dict[str, Any] = {
        "kind": "decide_ticket",
        "date": DATE,
        "ticket_id": TICKET,
        "acs": [
            {
                "label": "AC1",
                "proposed": True,
                "accepted": True,
                "proposed_by": "a",
                "accepted_by": "b",
            }
        ],
        "dod_verify_receipt": _receipt(),
        "guard_facts": facts,
    }
    return HandlerDodCloseoutSweep().handle(_request(payload))


def _receipt() -> str:
    verdict = {
        "status": "verified",
        **COUNTS,
        "checks": [{"evidence_id": "dod-1", "status": "verified", "binds_ac": ["AC1"]}],
    }
    return json.dumps({"result_model": STATE_MODEL, "result": verdict})


def test_open_children_keep_a_decided_ticket_open() -> None:
    assert str(_decide(clear_facts()).decision) == "done"
    child = [{"ticket_id": "OMN-90002", "state_type": "unstarted"}]
    result = _decide(clear_facts(children=child))
    assert str(result.decision) == "open", "let through"
    assert [u.label for u in result.ticket_unmet] == ["children:open"]
    assert result.comment_due is True


def test_exclusion_list_leaves_a_decided_ticket_untouched() -> None:
    result = _decide(clear_facts(excluded_ticket_ids=[TICKET]))
    assert str(result.decision) == "open", "let through"
    assert not result.comment_due
    assert result.comment_text is None
    assert result.ticked_description is None


def test_exclusion_list_absent_facts_hold_without_a_comment() -> None:
    result = _decide(None)
    assert str(result.decision) == "open", "let through"
    assert not result.comment_due
    assert result.comment_text is None
