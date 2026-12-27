# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A host's login is a pool label that no other host's login uses (OMN-27904).

The other hosts' labels are read from the login board, where each host's tick publishes which label
its login is. Two hosts on one label draw down one account together, so the host later in the
overlay's list moves to a usable label no host is on. Same fakes as the rotation tick's tests.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from omnimarket.nodes.node_claude_token_pool_effect.handlers.handler_claude_token_rotation_tick import (
    HandlerClaudeTokenRotation,
)
from omnimarket.nodes.node_claude_token_pool_effect.models.model_claude_token_pool import (
    ModelClaudeTokenPoolRequest,
)
from omnimarket.nodes.node_claude_token_pool_effect.models.model_claude_token_pool_status_view import (
    ModelPoolHostLogin,
)
from omnimarket.nodes.node_claude_token_pool_effect.models.model_claude_token_rotation import (
    ModelClaudeTokenRotationRequest,
    ModelRotationEvent,
    ModelRotationSpread,
)
from omnimarket.nodes.node_claude_token_pool_effect.runtime_claude_token_pool import (
    login_board_for,
    run_tick,
)
from tests.nodes.node_claude_token_pool_effect.test_claude_token_rotation_tick import (
    HOSTS,
    T0,
    Rig,
    overlay,
)

pytestmark = pytest.mark.unit

FIRST, LATER = HOSTS[0], HOSTS[2]
SHARED = "acct-a"


class FakeBoard:
    def __init__(self, *records: ModelPoolHostLogin) -> None:
        self.records = records

    def publish(self, login: ModelPoolHostLogin) -> None:
        self.records = (*self.records, login)

    def read(self) -> tuple[ModelPoolHostLogin, ...]:
        return self.records


def on(host: str, label: str, at: datetime = T0) -> ModelPoolHostLogin:
    return ModelPoolHostLogin(host=host, label=label, at=at)


def rig_for(tmp: Path, host: str, board: FakeBoard, *, spread: bool = True) -> Rig:
    rig = Rig(tmp, host=host)
    declared = overlay()
    if spread:
        declared = declared.model_copy(
            update={
                "spread": ModelRotationSpread(
                    enabled=True, in_use_longer_than_seconds=3600
                )
            }
        )
    rig.tick_handler = HandlerClaudeTokenRotation(
        pool=rig.pool,
        token_file=rig.token_file,
        marks_source=rig.source,
        overlay=declared,
        host=host,
        events_path=rig.events,
        now=rig.clock,
        login_board=board,
    )
    return rig


def test_the_later_host_leaves_a_login_another_host_is_on(tmp_path: Path) -> None:
    others = ("acct-b", "caia")
    rig = rig_for(
        tmp_path,
        LATER,
        FakeBoard(on(FIRST, SHARED), on(HOSTS[1], others[0]), on(HOSTS[3], others[1])),
    )
    rig.login(SHARED)
    result = rig.tick()
    assert result.outcome == "spread"
    assert result.from_label == SHARED
    assert rig.in_use() == result.to_label == "onexbot"  # the one label no host is on
    rows = [
        ModelRotationEvent.model_validate_json(line)
        for line in rig.events.read_text().splitlines()
    ]
    assert [(r.kind, r.reason, r.to_label) for r in rows] == [
        ("spread", "shared", "onexbot")
    ]
    # a new lane draws the pool's first token, so the move is pinned
    status = rig.pool.handle(ModelClaudeTokenPoolRequest(operation="status"))
    assert status.pinned == "onexbot"


def test_the_earlier_host_keeps_the_shared_login(tmp_path: Path) -> None:
    rig = rig_for(tmp_path, FIRST, FakeBoard(on(LATER, SHARED)))
    rig.login(SHARED)
    assert rig.tick().outcome == "kept"
    assert rig.in_use() == SHARED


def test_a_shared_login_is_kept_when_every_other_label_is_taken(
    tmp_path: Path,
) -> None:
    board = FakeBoard(
        on(FIRST, SHARED),
        on(HOSTS[1], "acct-b"),
        on(HOSTS[3], "caia"),
        on(HOSTS[4], "onexbot"),
    )
    rig = rig_for(tmp_path, LATER, board)
    rig.login(SHARED)
    assert rig.tick().outcome == "kept"
    assert rig.in_use() == SHARED


def test_a_stale_board_record_places_no_host(tmp_path: Path) -> None:
    old = T0 - timedelta(seconds=3 * 300 + 1)
    rig = rig_for(tmp_path, LATER, FakeBoard(on(FIRST, SHARED, at=old)))
    rig.login(SHARED)
    assert rig.tick().outcome == "kept"


def test_an_operator_assigned_login_is_not_moved(tmp_path: Path) -> None:
    rig = rig_for(tmp_path, LATER, FakeBoard(on(FIRST, SHARED)))
    rig.login(SHARED)
    rig.pool.handle(
        ModelClaudeTokenPoolRequest(operation="pin", label=SHARED, pinned_by="assign")
    )
    assert rig.tick().outcome == "kept"
    assert rig.in_use() == SHARED


def test_without_the_spread_rule_a_usable_shared_login_is_kept(tmp_path: Path) -> None:
    rig = rig_for(tmp_path, LATER, FakeBoard(on(FIRST, SHARED)), spread=False)
    rig.login(SHARED)
    assert rig.tick().outcome == "kept"


def test_a_dry_run_plans_the_move_and_writes_nothing(tmp_path: Path) -> None:
    rig = rig_for(tmp_path, LATER, FakeBoard(on(FIRST, SHARED)))
    rig.login(SHARED)
    result = rig.tick_handler.handle(
        ModelClaudeTokenRotationRequest(host=rig.host, dry_run=True)
    )
    assert result.outcome == "planned"
    assert result.to_label != SHARED
    assert rig.in_use() == SHARED
    assert not rig.events.exists()


@pytest.mark.parametrize("dead", [Rig.limit, Rig.revoke], ids=["limited", "revoked"])
def test_a_swap_off_a_dead_login_avoids_labels_other_hosts_are_on(
    tmp_path: Path, dead: Callable[[Rig, str], None]
) -> None:
    # of the three usable labels only acct-a has no host on it
    board = FakeBoard(on(HOSTS[1], "acct-b"), on(HOSTS[3], "onexbot"))
    rig = rig_for(tmp_path, LATER, board, spread=False)
    rig.login("caia")
    dead(rig, "caia")
    result = rig.tick()
    assert result.outcome == "swapped"
    assert result.to_label == "acct-a"


def test_a_swap_still_happens_when_every_usable_label_is_taken(tmp_path: Path) -> None:
    board = FakeBoard(
        on(FIRST, "acct-a"), on(HOSTS[1], "acct-b"), on(HOSTS[3], "onexbot")
    )
    rig = rig_for(tmp_path, LATER, board, spread=False)
    rig.login("caia")
    rig.limit("caia")
    result = rig.tick()
    assert result.outcome == "swapped"
    assert rig.in_use() in ("acct-a", "acct-b", "onexbot")


def test_the_production_tick_reads_the_login_board(tmp_path: Path) -> None:
    rig = Rig(tmp_path, host=LATER)
    declared = overlay().model_copy(
        update={
            "spread": ModelRotationSpread(enabled=True, in_use_longer_than_seconds=3600)
        }
    )
    home = rig.tmp / "home"
    rig.login(SHARED)
    board = login_board_for(LATER, declared, home)
    board.publish(on(FIRST, SHARED, at=datetime.now(T0.tzinfo)))
    result = run_tick(
        LATER, overlay=declared, home=home, pool=rig.pool, registry_root=tmp_path
    )
    assert result.outcome == "spread"
    assert rig.in_use() != SHARED
