# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A declared moved write gives every holder of the old topic the same rows on the new one (OMN-24005).

Seam: a contract's broker_acl_write_moves -> the reconcile effect -> the broker's ACL rows, with the settings write move the
packaged contracts declare. The holders are logins no declaration names, as the lab logins that lost the write were.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.models.broker_acl import ModelBrokerAclWriteMove
from omnimarket.models.broker_acl_reconcile import ModelBrokerAclReconcileRequest
from omnimarket.nodes.node_broker_acl_reconcile_effect.handlers import (
    driver_broker_acl as driver,
)
from omnimarket.nodes.node_broker_acl_reconcile_effect.handlers.handler_broker_acl_reconcile import (
    HandlerBrokerAclReconcile,
)
from tests.nodes.node_broker_acl_reconcile_effect.test_aggregates_declared_grants import (
    ENV,
    FakeRemote,
)
from tests.nodes.node_broker_acl_reconcile_effect.test_reconcile_removes_undeclared import (
    LOGINS,
    FakeBroker,
    handle,
    make_env,
)

pytestmark = pytest.mark.unit

OLD = "onex.evt.omnimarket.overlay-store-loaded.v1"
NEW = "onex.cmd.omnimarket.overlay-store-write-requested.v1"


def _topic(
    principal: str, name: str, operation: str, pattern: str = "LITERAL"
) -> driver.AclGrant:
    return driver.AclGrant(principal, "TOPIC", pattern, name, operation)


def _remote() -> FakeRemote:
    remote = FakeRemote()
    remote.live |= {
        _topic("User:hand-added-a", OLD, "WRITE"),
        _topic("User:hand-added-a", OLD, "DESCRIBE"),
        _topic("User:hand-added-b", OLD, "WRITE"),
        _topic("User:reader", OLD, "READ"),
    }
    return remote


def _on_new(remote: FakeRemote) -> set[tuple[str, str]]:
    return {
        (row.principal, row.operation)
        for row in remote.live
        if row.name == NEW and row.principal != "User:placeholder"
    }


def _handle(remote: FakeRemote, mode: str, env: dict[str, str] = ENV):
    return HandlerBrokerAclReconcile(environ=env, remote_runner=remote).handle(
        ModelBrokerAclReconcileRequest(mode=mode)
    )


def test_moved_write_dry_run_names_the_owed_rows_and_creates_nothing() -> None:
    remote = _remote()
    before = set(remote.live)
    result = _handle(remote, "dry_run")
    assert remote.live == before
    for row in (
        f"User:hand-added-a TOPIC LITERAL {NEW} WRITE",
        f"User:hand-added-a TOPIC LITERAL {NEW} DESCRIBE",
        f"User:hand-added-b TOPIC LITERAL {NEW} WRITE",
    ):
        assert row in result.missing_rows
    assert not any("User:reader" in row and NEW in row for row in result.missing_rows)


def test_moved_write_apply_adds_the_same_rows_and_removes_none() -> None:
    remote = _remote()
    before = set(remote.live)
    result = _handle(remote, "apply")
    assert result.exit_code == 0
    assert before <= remote.live
    added = {row for row in _on_new(remote) if row[0].startswith("User:hand-added")}
    assert added == {
        ("User:hand-added-a", "WRITE"),
        ("User:hand-added-a", "DESCRIBE"),
        ("User:hand-added-b", "WRITE"),
    }
    assert "User:reader" not in {principal for principal, _ in _on_new(remote)}
    assert all(command[2] != "delete" for command in remote.commands)


def test_moved_write_reconcile_keeps_both_sides_of_the_move(tmp_path: Path) -> None:
    """A managed login's old row, and a new row nothing declares, are both kept by a reconcile; the rest is owed."""
    login = LOGINS[0]
    held = (_topic(login, OLD, "WRITE"), _topic(login, NEW, "DESCRIBE"))
    broker = FakeBroker(held)
    plan = handle(make_env(tmp_path), broker, mode="dry_run", remove_names=(OLD, NEW))
    assert plan.would_remove_rows == ()
    assert f"{login} TOPIC LITERAL {NEW} WRITE" in plan.missing_rows
    result = handle(
        make_env(tmp_path / "apply"),
        broker,
        mode="reconcile",
        remove_names=(OLD, NEW),
        expected_removals=0,
    )
    assert result.error == ""
    assert result.exit_code == 0
    assert broker.live >= {*held, _topic(login, NEW, "WRITE")}
    assert not broker.deletes()


def test_moved_write_holders_by_prefix_and_a_chain_of_moves() -> None:
    """A covering prefixed row holds the old topic; a row already covering the new one owes nothing; moves chain."""
    third = "onex.cmd.omnimarket.overlay-store-third.v1"
    moves = (
        ModelBrokerAclWriteMove(node="n", from_topic=NEW, to_topic=third),
        ModelBrokerAclWriteMove(node="n", from_topic=OLD, to_topic=NEW),
    )
    live = frozenset(
        {
            _topic("User:by-prefix", "onex.evt.", "WRITE", "PREFIXED"),
            _topic("User:everywhere", "onex.", "WRITE", "PREFIXED"),
        }
    )
    assert driver.moved_write_rows(moves, live) == {
        _topic("User:by-prefix", NEW, "WRITE"),
        _topic("User:by-prefix", third, "WRITE"),
    }
