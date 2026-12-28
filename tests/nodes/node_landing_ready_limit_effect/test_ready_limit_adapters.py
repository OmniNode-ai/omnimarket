# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The live adapters over their own sources: the watcher's file, ledger rows and bus terminals (OMN-27100)."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import BaseModel

from omnimarket.models.scm import ModelScmTerminal, ModelScmTopics
from omnimarket.models.scm.model_scm_command import ModelScmBusReceipt
from omnimarket.nodes.node_landing_ready_limit_effect.adapters.ready_limit_adapters import (
    BusReadyWriter,
    LedgerReadyHolds,
    StoreReadySettings,
    WatcherReadyChanges,
)
from omnimarket.nodes.node_landing_ready_limit_effect.protocols.protocol_ready_limit_ports import (
    ReadyLimitReadError,
    ReadyLimitWriteError,
)
from omnimarket.protocols.protocol_ledger_rows_reader import LedgerReadError
from tests.nodes.node_landing_ready_limit_effect.support import (
    LABEL,
    NOW,
    REPO,
    settings,
)

pytestmark = pytest.mark.unit

HEAD = "a" * 40
NEW_HEAD = "b" * 40


def _state(**facts: Any) -> dict[str, Any]:
    """The watcher's record of one open change, in the shape its state file holds."""
    return {
        "last_tick": (NOW - timedelta(seconds=60)).isoformat(),
        "prs": {
            f"{REPO}#7": {
                "facts": {
                    "number": 7,
                    "head_sha": HEAD,
                    "title": "fix(OMN-11): synthetic",
                    "body": None,
                    "author": "operator",
                    "draft": False,
                    "labels": [LABEL],
                    "created_at": "2026-12-25T10:00:00Z",
                    "state": "OPEN",
                    **facts,
                },
                "ci": {
                    "sha": HEAD,
                    "total": 9,
                    "red": [],
                    "pending": ["unit"],
                },
                "queued": True,
                "review": {"merge_state": "DIRTY"},
            }
        },
    }


def _read(path: Path, state: object) -> Any:
    path.write_text(json.dumps(state), encoding="utf-8")
    return WatcherReadyChanges(path).read([REPO], now=NOW, max_age_seconds=600)


def test_the_watchers_record_becomes_a_change(tmp_path: Path) -> None:
    (change,) = _read(tmp_path / "state.json", _state())[REPO]
    assert (change.number, change.head_sha, change.labels) == (7, HEAD, (LABEL,))
    assert (change.queued, change.merge_state, change.checks_read) == (
        True,
        "DIRTY",
        True,
    )
    assert (change.red_checks, change.pending_checks, change.total_checks) == (0, 1, 9)


def test_ready_limit_proven_unlabelled_adapter_carries_the_check_runs(
    tmp_path: Path,
) -> None:
    """Without the runs no evidence check is ever read, and nothing comes back."""
    run = ["repo-evidence / dod-verify", "completed", "success", "2026-12-25T11:00:00Z"]
    state = _state()
    state["prs"][f"{REPO}#7"]["ci"]["runs"] = [run]
    (change,) = _read(tmp_path / "state.json", state)[REPO]
    assert change.check_runs == (tuple(run),)


def test_a_closed_change_and_another_repository_are_left_out(tmp_path: Path) -> None:
    state = _state(state="MERGED")
    state["prs"]["other-repo#1"] = _state()["prs"][f"{REPO}#7"]
    assert _read(tmp_path / "state.json", state) == {REPO: ()}


def _stale(state: dict[str, Any]) -> None:
    state["last_tick"] = (NOW - timedelta(seconds=601)).isoformat()


def _no_tick(state: dict[str, Any]) -> None:
    del state["last_tick"]


def _no_author(state: dict[str, Any]) -> None:
    del state["prs"][f"{REPO}#7"]["facts"]["author"]


@pytest.mark.parametrize("spoil", [_stale, _no_tick, _no_author])
def test_a_state_that_is_old_or_unreadable_is_refused(
    spoil: Callable[[dict[str, Any]], None], tmp_path: Path
) -> None:
    state = _state()
    spoil(state)
    with pytest.raises(ReadyLimitReadError, match="PR watcher state"):
        _read(tmp_path / "state.json", state)


def test_no_state_file_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ReadyLimitReadError):
        WatcherReadyChanges(tmp_path / "none").read(
            [REPO], now=NOW, max_age_seconds=600
        )


class Rows:
    def __init__(self, *rows: str, error: str = "") -> None:
        self._rows, self._error = rows, error

    def rows(self, **_: object) -> tuple[str, ...]:
        if self._error:
            raise LedgerReadError(self._error)
        return self._rows


def _hold(lane: str, cells: str) -> str:
    return (
        f"2026-12-25T10:00:00Z | HOLD | lane={lane} | id=2026-12-25T10:00:00Z-{lane}"
        f" | to=all | ticket=OMN-1 | {cells} | synthetic"
    )


def test_released_holds_are_gone_and_a_scoped_release_frees_one_change() -> None:
    holds = LedgerReadyHolds(
        Rows(
            _hold("kept", f"pr={REPO}#1,{REPO}#2 | until=2026-12-25T13:00:00Z"),
            _hold("ended", f"pr={REPO}#3"),
            "2026-12-25T11:00:00Z | RELEASE | lane=ended | "
            "re=2026-12-25T10:00:00Z-ended | ticket=OMN-1 | done",
            "2026-12-25T11:00:00Z | RELEASE | lane=kept | "
            f"re=2026-12-25T10:00:00Z-kept | pr={REPO}#1 | ticket=OMN-1 | freed",
        )
    ).read(window_hours=720)
    assert [(h.hold_id, h.pr) for h in holds] == [
        ("2026-12-25T10:00:00Z-kept", f"{REPO}#2")
    ]
    assert holds[0].until_at == NOW + timedelta(hours=1)


def test_an_unread_ledger_is_never_no_holds() -> None:
    with pytest.raises(ReadyLimitReadError, match="holds: no answer"):
        LedgerReadyHolds(Rows(error="no answer")).read(window_hours=720)


def test_no_settings_record_is_a_failed_read() -> None:
    with pytest.raises(ReadyLimitReadError, match="settings"):
        StoreReadySettings({}).read()


class Bus:
    """Answers each command from `answers`, in order."""

    def __init__(self, *answers: tuple[bool, dict[str, Any]]) -> None:
        self._answers = list(answers)
        self.sent: list[tuple[str, dict[str, Any]]] = []

    def __call__(
        self, topics: ModelScmTopics, request: BaseModel, correlation_id: UUID
    ) -> ModelScmTerminal:
        self.sent.append((topics.command, request.model_dump(mode="json")))
        failed, payload = self._answers.pop(0)
        return ModelScmTerminal(
            receipt=ModelScmBusReceipt(
                correlation_id=correlation_id,
                command_topic=topics.command,
                command_envelope_id=uuid4(),
                terminal_topic=topics.success,
            ),
            failed=failed,
            payload=payload,
        )


def _writer(bus: Bus) -> BusReadyWriter:
    ticks = iter(range(0, 1000, 10))
    return BusReadyWriter(
        settings(), call=bus, clock=lambda: float(next(ticks)), sleep=lambda _: None
    )


def test_each_write_is_pinned_to_its_head() -> None:
    bus = Bus((False, {}), (False, {}), (False, {}))
    writer = _writer(bus)
    writer.label(REPO, 7, HEAD, add=LABEL)
    writer.draft(REPO, 7, HEAD)
    writer.ready(REPO, 7, HEAD)
    sent = [body for _, body in bus.sent]
    assert [b["operation"] for b in sent] == ["pr_label", "pr_edit", "pr_ready"]
    assert {b["expected_head_sha"] for b in sent} == {HEAD}
    assert {b["repo"] for b in sent} == {f"OmniNode-ai/{REPO}"}
    assert sent[0]["add_labels"] == [LABEL]
    assert sent[1]["draft"] is True


@pytest.mark.parametrize(
    "answer",
    [
        (True, {"reason": "label_not_allowed", "detail": "synthetic"}),
        (False, {"outcome": "failed", "reason": "label_not_allowed"}),
        (False, {"status": "failed", "result": {"reason": "label_not_allowed"}}),
    ],
)
def test_a_refused_write_is_named(answer: tuple[bool, dict[str, Any]]) -> None:
    with pytest.raises(ReadyLimitWriteError, match="label_not_allowed"):
        _writer(Bus(answer)).label(REPO, 7, HEAD, add=LABEL)


def test_a_base_update_answers_the_new_head() -> None:
    bus = Bus(
        (False, {}),
        (False, {"pr_state": {"head_sha": HEAD}}),
        (False, {"pr_state": {"head_sha": NEW_HEAD}}),
    )
    assert _writer(bus).update_base(REPO, 7, HEAD) == NEW_HEAD
    assert [b["operation"] for _, b in bus.sent] == [
        "update_branch",
        "read_pr_state",
        "read_pr_state",
    ]


def test_a_base_that_is_in_already_keeps_the_head() -> None:
    detail = {"reason": "validation_failed", "detail": "There are no new commits on"}
    assert _writer(Bus((True, detail))).update_base(REPO, 7, HEAD) == HEAD


@pytest.mark.parametrize(
    "answers",
    [
        ((True, {"reason": "update_branch_conflict", "detail": "conflict"}),),
        ((False, {}), *[(False, {"pr_state": {"head_sha": HEAD}})] * 5),
    ],
)
def test_a_conflict_or_a_head_that_never_shows_is_refused(
    answers: tuple[tuple[bool, dict[str, Any]], ...],
) -> None:
    with pytest.raises(ReadyLimitWriteError, match="base update"):
        _writer(Bus(*answers)).update_base(REPO, 7, HEAD)
