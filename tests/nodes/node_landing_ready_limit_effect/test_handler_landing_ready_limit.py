# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One pass over fake ports: what is written, in which order, and when nothing is (OMN-27100)."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
import yaml

from omnimarket.nodes.node_landing_ready_limit_effect import HandlerLandingReadyLimit
from omnimarket.nodes.node_landing_ready_limit_effect.container.container_ready_limit import (
    build_container,
)
from omnimarket.nodes.node_landing_ready_limit_effect.models.model_ready_limit import (
    ModelReadyChange,
    ModelReadyLimitRequest,
    ModelReadyLimitResult,
    ModelReadyRow,
)
from omnimarket.nodes.node_landing_ready_limit_effect.runtime_ready_limit_tick import (
    exit_code,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_gate_facts import (
    ModelPrLandingLedgerHold,
)
from tests.nodes.node_landing_ready_limit_effect.support import (
    FIRST,
    LABEL,
    MOVED,
    NOW,
    REPO,
    REST,
    Ports,
    change,
    settings,
    waiting,
)

pytestmark = pytest.mark.unit

CORRELATION = UUID("00000000-0000-4000-8000-000000000001")


def run(
    ports: Ports, request: ModelReadyLimitRequest | None = None
) -> ModelReadyLimitResult:
    handler = build_container(ports).get_service(HandlerLandingReadyLimit)
    result: ModelReadyLimitResult = handler.handle(
        request or ModelReadyLimitRequest(correlation_id=CORRELATION)
    )
    return result


OVER = [change(1), change(2), change(3)]


def test_a_draft_is_labelled_before_it_is_made() -> None:
    ports = Ports(OVER)
    result = run(ports)
    head = f"{3:040x}"
    assert result.acted
    assert ports.writes == [("label", 3, head, LABEL), ("draft", 3, head)]


def test_a_change_comes_back_base_first_at_the_new_head() -> None:
    ports = Ports([waiting(4, FIRST)])
    result = run(ports)
    assert ports.writes == [
        ("update_base", 4, f"{4:040x}"),
        ("ready", 4, MOVED),
        ("unlabel", 4, MOVED, LABEL),
    ]
    assert [(w.move, w.done) for w in result.writes] == [("return", True)]


@pytest.mark.parametrize("fails", ["settings", "changes", "holds", "tickets"])
def test_a_failed_read_changes_nothing_and_says_so(fails: str) -> None:
    ports = Ports(OVER, fails=fails)
    result = run(ports)
    assert ports.writes == []
    assert (result.acted, result.plans) == (False, ())
    assert result.unread == f"{fails}: no answer"


@pytest.mark.parametrize("how", ["act false", "shadow", "request settings"])
def test_a_shadow_pass_decides_and_writes_nothing(how: str) -> None:
    ports = Ports(OVER, config=settings(act=how != "act false"))
    result = run(
        ports,
        ModelReadyLimitRequest(
            correlation_id=CORRELATION,
            shadow=how == "shadow",
            settings=settings() if how == "request settings" else None,
        ),
    )
    assert ports.writes == []
    assert not result.acted
    assert [row.number for row in result.plans[0].moved("draft")] == [3]


def test_nothing_comes_back_after_a_draft_that_failed() -> None:
    changes = [change(1), change(2), waiting(9, FIRST)]
    moved = Ports(changes)
    run(moved)
    assert [w[0] for w in moved.writes] == [
        "label",
        "draft",
        "update_base",
        "ready",
        "unlabel",
    ]
    failed = Ports(changes, fails="draft")
    result = run(failed)
    assert [w[0] for w in failed.writes] == ["label", "draft"]
    assert [(w.done, w.detail) for w in result.writes] == [(False, "draft: refused")]


def test_a_base_that_does_not_go_in_leaves_a_labelled_draft() -> None:
    ports = Ports([waiting(4), waiting(5)], fails="update_base")
    result = run(ports)
    assert [w[:2] for w in ports.writes] == [("update_base", 4), ("update_base", 5)]
    assert not any(w.done for w in result.writes)


@pytest.mark.parametrize(
    ("until_hour", "pr", "drafted"),
    [(13, f"{REPO}#3", False), (11, f"{REPO}#3", True), (13, f"{REPO}#4", True)],
)
def test_only_a_hold_in_force_on_the_change_keeps_it(
    until_hour: int, pr: str, drafted: bool
) -> None:
    hold = ModelPrLandingLedgerHold(
        hold_id="hold-1",
        repo=None,
        pr=pr,
        surface=None,
        until_at=NOW.replace(hour=until_hour),
        raw_row="synthetic hold",
    )
    ports = Ports(OVER, holds=(hold,))
    result = run(ports)
    assert (3 in {r.number for r in result.plans[0].moved("draft")}) is drafted


def test_tickets_are_read_one_level_at_a_time_and_never_past_a_named_one() -> None:
    ports = Ports([change(1, FIRST), change(2), change(9, author="collaborator")])
    run(ports)
    assert ports.asked == [["OMN-11", "OMN-13"]]


def named(*names: str, **fields: object) -> ModelReadyLimitRequest:
    return ModelReadyLimitRequest(
        correlation_id=CORRELATION, label_drafts=names, **fields
    )


def test_a_draft_made_by_hand_gets_the_label_once_and_then_comes_back() -> None:
    hand_made = change(4, FIRST, draft=True)
    ports = Ports([hand_made])
    assert run(ports).plans[0].rows == ()

    result = run(ports, named(f"{REPO}#4"))
    assert ports.writes == [("label", 4, f"{4:040x}", LABEL)]
    assert [(w.move, w.done) for w in result.writes] == [("label", True)]
    assert exit_code(result, named=True) == 0

    labelled = Ports([hand_made.model_copy(update={"labels": (LABEL,)})])
    assert run(labelled, named(f"{REPO}#4")).writes == ()
    run(labelled)
    assert [w[0] for w in labelled.writes] == ["update_base", "ready", "unlabel"]


@pytest.mark.parametrize(
    ("fields", "why"),
    [
        ({"draft": True, "author": "collaborator"}, "another author's change"),
        ({"draft": False}, "not a draft"),
        (None, "not an open change the watcher read"),
    ],
)
def test_a_named_change_that_is_not_a_draft_of_ours_is_left(
    fields: dict[str, object] | None, why: str
) -> None:
    ports = Ports([] if fields is None else [change(4, **fields)])
    result = run(ports, named(f"{REPO}#4"))
    assert ports.writes == []
    assert [(r.move, r.why) for r in result.plans[0].rows] == [("leave", why)]
    assert exit_code(result, named=True) == 1


def test_a_held_named_draft_is_left() -> None:
    hold = ModelPrLandingLedgerHold(
        hold_id="hold-1",
        repo=None,
        pr=f"{REPO}#4",
        surface=None,
        until_at=NOW.replace(hour=13),
        raw_row="synthetic hold",
    )
    ports = Ports([change(4, draft=True)], holds=(hold,))
    result = run(ports, named(f"{REPO}#4"))
    assert ports.writes == []
    assert [r.why for r in result.plans[0].rows] == ["held by hold-1"]


@pytest.mark.parametrize("how", ["act false", "shadow"])
def test_the_install_step_writes_nothing_while_the_limit_is_off(how: str) -> None:
    ports = Ports([change(4, draft=True)], config=settings(act=how != "act false"))
    result = run(ports, named(f"{REPO}#4", shadow=how == "shadow"))
    assert ports.writes == []
    assert [r.move for r in result.plans[0].rows] == ["label"]


def test_a_repository_the_record_does_not_declare_changes_nothing() -> None:
    ports = Ports([change(4, draft=True)])
    result = run(ports, named("other-repo#4"))
    assert ports.writes == []
    assert (result.plans, exit_code(result, named=True)) == ((), 3)


_GATE = "repo-evidence / dod-verify"
_REAL_RUN = subprocess.run
_OWED = {"label": "AC6", "proposed_by": "lane=writer"}
_ACCEPTED = {**_OWED, "accepted_by": "lane=reader"}


def _contract(
    *records: dict[str, str],
    delivers: tuple[str, ...] = ("AC6",),
    place: str = "context",
    binds: tuple[str, ...] = (),
) -> dict[str, object]:
    """A ticket contract that records acceptance in one of the two places a contract may."""
    item: dict[str, object] = {"id": "dod-1", "binds_ac": list(binds)}
    context: dict[str, object] = {}
    if place == "item":
        item["ac_bindings"] = list(records)
    else:
        context["ac_binding_provenance"] = {"dod-1": list(records)}
    return {"delivers": list(delivers), "dod_evidence": [item], "context": context}


@pytest.fixture(autouse=True)
def contracts(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Any]:
    """Git's answer for a contract: ``head`` at a head, ``base`` at the landing branch; None is not there."""
    found: dict[str, Any] = {"head": _contract(_ACCEPTED), "base": None, "asked": []}

    def show(argv: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        found["asked"].append(argv)
        ref = argv[-1].partition(":")[0]
        contract = found["base" if ref == "origin/HEAD" else "head"]
        code = 128 if contract is None else 0
        return subprocess.CompletedProcess(argv, code, yaml.safe_dump(contract), "")

    monkeypatch.setenv("OMNIBASE_PATH", str(tmp_path))
    monkeypatch.setattr(subprocess, "run", show)
    return found


_PASSED = ((_GATE, "completed", "success", "2026-12-25T11:00:00Z"),)


def _proven(number: int, ticket: str = REST, **fields: object) -> ModelReadyChange:
    """A draft of ours with no label whose body proves its present head on the lab."""
    return change(
        number,
        ticket,
        draft=True,
        **{
            "body": f"Lab: host=h1 lane=l head={number:040x} command=`t` observed=3 passed",
            "check_runs": _PASSED,
            "merge_state": "BLOCKED",
            **fields,
        },
    )


def _rows(ports: Ports) -> dict[int, ModelReadyRow]:
    return {row.number: row for row in run(ports).plans[0].rows}


def test_ready_limit_proven_unlabelled_draft_comes_back_in_order() -> None:
    """Class first, then oldest, two returns a pass."""
    changes = [_proven(3), _proven(5, FIRST), _proven(4)]
    rows = _rows(Ports(changes, config=settings(5)))
    assert [rows[n].move for n in (5, 3, 4)] == ["return", "return", "wait"]
    assert not rows[5].labelled


def test_ready_limit_proven_unlabelled_is_labelled_then_comes_back() -> None:
    """The label goes on first, so a return that fails part way is retried as a labelled draft."""
    ports = Ports([_proven(4, FIRST), change(5, draft=True)])
    result = run(ports)
    head = f"{4:040x}"
    assert ports.writes == [
        ("label", 4, head, LABEL),
        ("update_base", 4, head),
        ("ready", 4, MOVED),
        ("unlabel", 4, MOVED, LABEL),
    ]
    assert [row.number for row in result.plans[0].rows] == [4]
    failed = Ports([_proven(4, FIRST)], fails="update_base")
    run(failed)
    assert [w[:2] for w in failed.writes] == [("label", 4), ("update_base", 4)]


@pytest.mark.parametrize(
    ("fields", "why"),
    [
        ({"merge_state": "DIRTY"}, "conflicts with its base"),
        (
            {"check_runs": ((_GATE, "completed", "failure", ""),)},
            f"{_GATE} failed: a new binding may be unaccepted",
        ),
        ({"check_runs": ((_GATE, "in_progress", "", ""),)}, f"{_GATE} not read"),
        ({"check_runs": ()}, f"{_GATE} not read"),
        ({"checks_read": False}, f"{_GATE} not read"),
        ({"merge_state": None}, "conflict with its base not read"),
        ({"merge_state": "UNKNOWN"}, "conflict with its base not read"),
    ],
)
def test_ready_limit_proven_unlabelled_exclusions_keep_the_draft(
    fields: dict[str, object], why: str
) -> None:
    ports = Ports([_proven(1, **fields)])
    result = run(ports)
    assert [(r.move, r.why) for r in result.plans[0].rows] == [("leave", why)]
    assert ports.writes == []


def test_ready_limit_proven_unlabelled_held_draft_is_not_touched() -> None:
    hold = ModelPrLandingLedgerHold(
        hold_id="hold-1",
        repo=None,
        pr=f"{REPO}#1",
        surface=None,
        until_at=NOW.replace(hour=13),
        raw_row="synthetic hold",
    )
    ports = Ports([_proven(1)], holds=(hold,))
    assert [r.why for r in run(ports).plans[0].rows] == ["held by hold-1"]
    assert ports.writes == []


@pytest.mark.parametrize(
    "sentence",
    [
        "Refs OMN-13. It does not close the ticket.",
        "AC1 is not proven by this change.",
        "This branch is stacked on pull request 7.",
        "Do not merge this yet.",
        "Draft: not ready to land.",
    ],
)
def test_ready_limit_proven_unlabelled_not_ready_sentence_keeps_the_draft(
    sentence: str,
) -> None:
    body = f"{_proven(1).body}\n\n{sentence}"
    row = _rows(Ports([_proven(1, body=body)]))[1]
    assert row.move == "leave"
    assert row.why.startswith("its body says it is not ready")


@pytest.mark.parametrize(
    "body",
    [
        "",
        f"Lab: host=h1 head={2:040x} observed=3 passed",
        f"Lab: host=h1 head={1:040x} observed=1 failed",
        f"Lab: head={1:040x} observed=3 passed\nLab: head={2:040x} observed=3 passed",
    ],
)
def test_ready_limit_proven_unlabelled_needs_a_passing_line_at_the_head(
    body: str,
) -> None:
    ports = Ports([_proven(1, body=body)])
    assert run(ports).plans[0].rows == ()
    assert ports.writes == []


def test_ready_limit_proven_unlabelled_full_limit_brings_none() -> None:
    rows = _rows(Ports([change(1), change(2), _proven(3)]))
    assert {n: r.move for n, r in rows.items()} == {1: "keep", 2: "keep", 3: "wait"}


@pytest.mark.parametrize(
    "contract",
    [
        _contract(_OWED),
        _contract(_OWED, place="item"),
        _contract({**_OWED, "accepted_by": "lane=writer"}),
        _contract(_ACCEPTED, {"label": "AC7", "proposed_by": "lane=writer"}),
        _contract(_ACCEPTED, binds=("AC7",)),
        _contract(),
    ],
    ids=["provenance", "item", "self", "added-undelivered", "no-record", "none"],
)
def test_ready_limit_proven_unlabelled_unaccepted_binding_keeps_the_draft(
    contracts: dict[str, Any], contract: dict[str, object]
) -> None:
    """A passed evidence check is not an acceptance: the contract at the head is read."""
    contracts["head"] = contract
    ports = Ports([_proven(1)])
    (row,) = run(ports).plans[0].rows
    assert (row.move, ports.writes) == ("leave", [])
    assert "second lane" in row.why


@pytest.mark.parametrize("place", ["context", "item"])
def test_ready_limit_proven_unlabelled_acceptance_is_read_from_both_places(
    contracts: dict[str, Any], tmp_path: Path, place: str
) -> None:
    contracts["head"] = _contract(_ACCEPTED, place=place)
    assert _rows(Ports([_proven(1)]))[1].move == "return"
    at = f"{1:040x}:contracts/{REST}.yaml"
    assert ["git", "-C", str(tmp_path / REPO), "show", at] in contracts["asked"]


def test_ready_limit_proven_unlabelled_old_unaccepted_binding_is_not_new(
    contracts: dict[str, Any],
) -> None:
    """A binding the landing branch already holds does not keep the draft, unless the change delivers it."""
    old = {"label": "AC1", "proposed_by": "lane=old"}
    contracts["head"] = _contract(_ACCEPTED, old)
    contracts["base"] = _contract(old)
    assert _rows(Ports([_proven(1)]))[1].move == "return"
    contracts["head"] = _contract(_ACCEPTED, old, delivers=("AC1", "AC6"))
    assert _rows(Ports([_proven(1)]))[1].move == "leave"


def test_ready_limit_proven_unlabelled_unread_contract_keeps_the_draft(
    contracts: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    contracts["head"] = None
    why = "binding acceptance at its head not read"
    assert _rows(Ports([_proven(1)]))[1].why == why
    contracts["head"] = _contract(_ACCEPTED)
    monkeypatch.delenv("OMNIBASE_PATH")
    monkeypatch.delenv("ONEX_WORKSPACE_CONFIG_ROOT", raising=False)
    assert _rows(Ports([_proven(1)]))[1].why == why


def test_ready_limit_proven_unlabelled_retry_reads_the_bindings_again(
    contracts: dict[str, Any],
) -> None:
    """A return that stopped left the label on: a binding added since still keeps it a draft."""
    contracts["head"] = _contract(_OWED)
    ports = Ports([waiting(1)])
    (row,) = run(ports).plans[0].rows
    assert (row.move, row.labelled, ports.writes) == ("leave", True, [])
    contracts["head"] = None
    assert _rows(Ports([waiting(1)]))[1].move == "return"


@pytest.mark.parametrize(
    "sentence",
    [
        "Stays draft.",
        "Please keep this draft until that is checked.",
        "Draft until #2711 is on dev.",
        "It stays a draft.",
        "Leave it as a draft for now.",
        "This remains in draft.",
        "This change will not close the ticket.",
        "The second criterion is not yet proven.",
    ],
)
def test_ready_limit_proven_unlabelled_says_it_stays_a_draft(sentence: str) -> None:
    ports = Ports([_proven(1, body=f"{_proven(1).body}\n\n{sentence}")])
    (row,) = run(ports).plans[0].rows
    assert (row.move, ports.writes) == ("leave", [])
    assert row.why.startswith("its body says it is not ready")


def test_ready_limit_proven_unlabelled_lab_line_runs_on_to_its_result() -> None:
    body = f"Lab: host=h1 head={1:040x} command=`t`\nobserved=3 passed"
    assert _rows(Ports([_proven(1, body=body)]))[1].move == "return"


def test_ready_limit_proven_unlabelled_only_the_evidence_check_is_judged() -> None:
    other = ("unit", "completed", "failure", "")
    assert _rows(Ports([_proven(1, check_runs=(other, *_PASSED))]))[1].move == "return"
    other = ("unit", "completed", "success", "")
    assert _rows(Ports([_proven(1, check_runs=(other,))]))[1].why == f"{_GATE} not read"


def test_ready_limit_proven_unlabelled_reads_the_contract_git_holds(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Real git: the head's contract and the landing branch's, under the workspace root."""
    monkeypatch.setattr(subprocess, "run", _REAL_RUN)
    clone = tmp_path / REPO
    (clone / "contracts").mkdir(parents=True)

    def git(*args: str) -> str:
        identity = ("-c", "user.name=t", "-c", "user.email=t@example.invalid")
        argv = ["git", "-C", str(clone), *identity, "-c", "commit.gpgsign=false", *args]
        return _REAL_RUN(
            argv, check=True, capture_output=True, text=True
        ).stdout.strip()

    def commit(contract: dict[str, object]) -> str:
        path = clone / "contracts" / f"{REST}.yaml"
        path.write_text(yaml.safe_dump(contract), encoding="utf-8")
        git("add", "-A")
        git("commit", "-qm", "c", "--no-verify")
        return git("rev-parse", "HEAD")

    git("init", "-q")
    git("update-ref", "refs/remotes/origin/HEAD", commit({"delivers": []}))
    owed, accepted = commit(_contract(_OWED)), commit(_contract(_ACCEPTED))
    for head, move in ((owed, "leave"), (accepted, "return")):
        body = f"Lab: host=h1 head={head} observed=3 passed"
        assert _rows(Ports([_proven(1, head_sha=head, body=body)]))[1].move == move
