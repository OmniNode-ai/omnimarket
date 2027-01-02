# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An older key save that arrives late leaves the route of the newer one (OMN-26992 AC16).

Each save is published under its own key reference, so two saves of one company
have no order between them. The route row was overwritten by whichever event
arrived last: the selector still chose the new key, and the call went to the
older save's address. Failure modes, each with a test below:

  L1  the older save arrives after the newer one;
  L2  an event is delivered twice;
  L3  a key saved before revisions existed is delivered again after the winner;
  L4  a writer rolled back to an older build saves a key without a revision:
      it is the customer's newest key and must get its route;
  L5  the newer save is undone: the older key answers again, on its own models,
      and on its own address when its event arrives after the undo;
  L6  another provider or another company loses its route to a higher revision
      that is not its own;
  L7  a late event lowers a stored revision;
  L10 the newer save stored its key and failed before its route: a company
      without a route must get the older save's one, not none;
  L11 the cloud writer loses its route write to other saves every time: it must
      say so, so that the event is delivered again, not report success;
  L13 the process stops right after the refused route write: the older key is
      left without its own models;
  L14 another provider took the route after the newer save and was revoked, then
      the older save arrives: it fills the emptied route with its own address,
      and the newer key is used there for good;
  L15 the older save names the route's version: it takes the newer route, or
      the log blames a version that was right;
  L16 the newer key has expired: the late older save takes the route row back
      (in the Postgres file);
  L17 the same with a newer key that is bound to one computer;
  L18 the company has moved on to another provider since: its tasks get no key,
      although that provider's key is good;
  L19 the newer key names a workspace and the older one none, or another one.

The local store. The same rule on Postgres, and two events at the same moment:
``tests/integration/test_omn26992_late_save_postgres.py``.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest

from omnimarket.nodes.node_projection_tenant_credentials.handlers.handler_credential_route_write import (
    HandlerCredentialRowWrite,
)
from omnimarket.nodes.node_projection_tenant_credentials.handlers.handler_tenant_credentials_projection import (
    HandlerTenantCredentialsProjectionRunner,
)
from omnimarket.nodes.node_projection_tenant_credentials.handlers.handler_tenant_credentials_store import (
    CREDENTIALS_TABLE,
    OVERLAY_TABLE,
    apply_credential_registered,
    apply_credential_revoked,
)
from omnimarket.projection.runner import MessageMeta
from omnimarket.projection.sqlite_database import SqliteDatabaseAdapter
from omnimarket.routing.tenant_overlay_resolver import resolve_tenant_overlay

pytestmark = pytest.mark.unit

# Two plans of one provider with different addresses.
_OLD_URL = "https://api.anthropic.com/v1/chat/completions"
_NEW_URL = "https://api.anthropic.com/v1/messages"


def _save(ref: str, revision: int | None, **extra: Any) -> dict[str, Any]:
    old = ref.endswith("old")
    model = f"{ref}-model"
    fields: dict[str, Any] = {
        "tenant_id": "tenant-a",
        "provider": "anthropic",
        "name": ref,
        "api_key_ref": ref,
        "models": [model],
        "metadata": {"model": model, "plan": "api" if old else "api_native"},
    }
    if revision is not None:
        fields |= {"key_slot": "provider", "winner_revision": revision}
    return fields | extra


_OLD = _save("old", 1)
_NEW = _save("new", 2)


@pytest.fixture
def db(tmp_path: Path) -> SqliteDatabaseAdapter:
    return SqliteDatabaseAdapter(tmp_path / "credentials.sqlite")


def _apply(db: SqliteDatabaseAdapter, *events: dict[str, Any]) -> None:
    for event in events:
        apply_credential_registered(event, db)


def _store_key_only(db: SqliteDatabaseAdapter, event: dict[str, Any]) -> None:
    """A save that stored its key and failed before its route."""
    stored = ("tenant_id", "provider", "name", "api_key_ref", "key_slot")
    db.write_credential_row(
        HandlerCredentialRowWrite.registered(
            {column: event[column] for column in (*stored, "winner_revision")}
        )
    )


def _used(db: SqliteDatabaseAdapter, tenant: str = "tenant-a") -> tuple[Any, ...]:
    """What a task runs on: the key, its address and its model."""
    route = resolve_tenant_overlay(
        db, tenant_id=tenant, task_type="document", selector_key="corr-1"
    )
    assert route is not None
    return route.secret_ref, route.endpoint_url, route.model_name


def _revision(db: SqliteDatabaseAdapter, ref: str) -> object:
    return db.query(CREDENTIALS_TABLE, {"api_key_ref": ref})[0]["winner_revision"]


def test_saves_in_order_use_the_newer_one(db: SqliteDatabaseAdapter) -> None:
    # The control: the reader can show either address.
    _apply(db, _OLD)
    assert _used(db) == ("old", _OLD_URL, "old-model")
    _apply(db, _NEW)
    assert _used(db) == ("new", _NEW_URL, "new-model")


def test_l1_an_older_save_that_arrives_late_leaves_the_newer_route(
    db: SqliteDatabaseAdapter,
) -> None:
    _apply(db, _NEW, _OLD)
    assert _used(db) == ("new", _NEW_URL, "new-model")
    assert db.query(OVERLAY_TABLE)[0]["secret_ref"] == "new"
    # The old key's revoke then has no route to blank, so nothing stays wrong.
    apply_credential_revoked(_OLD, db)
    assert _used(db) == ("new", _NEW_URL, "new-model")
    assert db.query(OVERLAY_TABLE)[0]["secret_ref"] == "new"


@pytest.mark.parametrize(
    "events", [(_NEW, _OLD, _OLD), (_OLD, _NEW, _OLD), (_NEW, _OLD, _NEW)]
)
def test_l2_a_repeated_event_leaves_the_newer_route(
    db: SqliteDatabaseAdapter, events: tuple[dict[str, Any], ...]
) -> None:
    _apply(db, *events)
    assert _used(db) == ("new", _NEW_URL, "new-model")


def test_l3_a_repeated_save_from_before_revisions_leaves_the_winner_route(
    db: SqliteDatabaseAdapter,
) -> None:
    before_revisions = _save("old", None)
    _apply(db, before_revisions, _NEW, before_revisions)
    assert _used(db) == ("new", _NEW_URL, "new-model")


def test_l4_a_later_save_of_an_older_writer_gets_its_route(
    db: SqliteDatabaseAdapter,
) -> None:
    _apply(db, _NEW, _save("old", None))
    assert db.query(OVERLAY_TABLE)[0]["secret_ref"] == "old"


def test_l5_the_older_save_that_arrives_after_an_undone_one_answers(
    db: SqliteDatabaseAdapter,
) -> None:
    _apply(db, _NEW)
    apply_credential_revoked(_NEW, db)
    _apply(db, _OLD)
    assert _used(db) == ("old", _OLD_URL, "old-model")


def test_l5_the_older_save_keeps_its_models_for_an_undo_that_comes_later(
    db: SqliteDatabaseAdapter,
) -> None:
    # One plan, as every save has that names none. The route is not the older
    # key's while the newer save stands, but its own models are kept.
    new = _save("new", 2, metadata={"plan": "api"})
    _apply(db, new, _OLD)
    assert _used(db)[0] == "new"
    apply_credential_revoked(new, db)
    assert _used(db) == ("old", _OLD_URL, "old-model")


def test_l6_a_higher_revision_elsewhere_does_not_hold_a_route_back(
    db: SqliteDatabaseAdapter,
) -> None:
    _apply(
        db,
        _save("other-company", 9, tenant_id="tenant-b"),
        _save("other-provider", 9, provider="openai", metadata={}),
        _save("other-slot", 9, key_slot="second-account"),
        _save("other-member", 9, member_id="member-1"),
        _OLD,
    )
    row = db.query(OVERLAY_TABLE, {"tenant_id": "tenant-a"})[0]
    assert (row["secret_ref"], row["endpoint_url"]) == ("old", _OLD_URL)
    assert _used(db, "tenant-b")[0] == "other-company"


def test_l7_a_late_older_event_lowers_no_revision(db: SqliteDatabaseAdapter) -> None:
    _apply(db, _NEW, _OLD, _save("new", None))
    assert (_revision(db, "new"), _revision(db, "old")) == (2, 1)


def test_l10_a_company_without_a_route_gets_the_older_one(
    db: SqliteDatabaseAdapter,
) -> None:
    _store_key_only(db, _NEW)
    _apply(db, _OLD)
    assert db.query(OVERLAY_TABLE)[0]["secret_ref"] == "old"
    # The newer save's event is delivered again and takes its route.
    _apply(db, _NEW)
    assert _used(db) == ("new", _NEW_URL, "new-model")


def test_l13_a_stop_after_the_refused_route_write_loses_no_models(
    db: SqliteDatabaseAdapter, monkeypatch: pytest.MonkeyPatch
) -> None:
    _apply(db, _NEW)
    write = db.replace_credential_route

    def then_stop(plan: Any) -> Any:
        write(plan)
        raise RuntimeError("stopped")

    monkeypatch.setattr(db, "replace_credential_route", then_stop)
    with pytest.raises(RuntimeError, match="stopped"):
        _apply(db, _OLD)
    row = db.query(CREDENTIALS_TABLE, {"api_key_ref": "old"})[0]
    assert row["models"] == ["old-model"]
    assert _used(db) == ("new", _NEW_URL, "new-model")


def test_l14_a_late_save_leaves_an_emptied_route_empty(
    db: SqliteDatabaseAdapter,
) -> None:
    other = _save("other", None, provider="openai", metadata={})
    _apply(db, _NEW, other)
    apply_credential_revoked(other, db)
    assert db.query(OVERLAY_TABLE)[0]["secret_ref"] is None
    _apply(db, _OLD)
    route = db.query(OVERLAY_TABLE)[0]
    assert route["secret_ref"] is None
    assert route["endpoint_url"] != _OLD_URL
    # A task finds no key; before, it ran the newer key at the older address.
    used = resolve_tenant_overlay(
        db, tenant_id="tenant-a", task_type="document", selector_key="corr-1"
    )
    assert used is None or used.secret_ref is None
    # What the customer does: save the key again.
    _apply(db, _save("newest", 3))
    assert _used(db) == ("newest", _NEW_URL, "newest-model")


def test_l15_the_right_version_does_not_give_an_older_save_the_route(
    db: SqliteDatabaseAdapter, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    _apply(db, _NEW)
    version = db.query(OVERLAY_TABLE)[0]["version"]
    _apply(db, _OLD | {"expected_version": version})
    assert db.query(OVERLAY_TABLE)[0]["secret_ref"] == "new"
    assert "a newer save of the same key slot" in caplog.text
    assert "version_conflict" not in caplog.text
    # The control: a version that is wrong is still reported as one.
    _apply(db, _save("newest", 3, expected_version=int(str(version)) + 5))
    assert "credential_models_version_conflict" in caplog.text


@pytest.mark.asyncio
async def test_l11_a_route_write_that_always_loses_is_an_error() -> None:
    tries = 0

    async def execute(sql: str, *_args: Any, **_kwargs: Any) -> list[dict[str, Any]]:
        nonlocal tries
        if "INSERT INTO delegation_routing_tenant_overlay" not in sql:
            return []
        tries += 1
        return [{"id": None, "superseded": False, "overtaken": True}]

    runner = HandlerTenantCredentialsProjectionRunner()
    runner._db = AsyncMock()
    runner._db.execute = AsyncMock(side_effect=execute)
    topic = "onex.evt.omnimarket.credential-registered.v1"
    event = _save("new", 2, tenant_id="5d1f6c1e-0b4a-4c53-8f0e-3b8f1b9a7c01")
    with pytest.raises(RuntimeError, match="route changed during every attempt"):
        await runner.project_event(
            topic,
            event,
            MessageMeta(partition=0, offset=1, fallback_id="l11", topic=topic),
        )
    assert tries == 10


def _route(db: SqliteDatabaseAdapter) -> tuple[Any, ...]:
    row = db.query(OVERLAY_TABLE)[0]
    return row["secret_ref"], row["endpoint_url"]


def test_l17_a_late_older_save_leaves_the_route_of_a_newer_bound_key(
    db: SqliteDatabaseAdapter,
) -> None:
    _apply(db, _save("bound", 2, bound_host="h200"), _OLD)
    assert _route(db) == ("bound", _NEW_URL)
    assert _used(db)[0] is None


def test_l18_a_late_older_save_does_not_take_the_route_from_another_providers_key(
    db: SqliteDatabaseAdapter,
) -> None:
    _apply(
        db,
        _save("bound", 2, bound_host="h200"),
        _save("other", None, provider="openai", metadata={}),
    )
    before = _used(db)
    assert before[0] == "other"
    _apply(db, _OLD)
    assert _used(db) == before


@pytest.mark.parametrize(
    ("older", "newer"),
    [(None, "workspace-2"), ("workspace-1", None), ("workspace-1", "workspace-2")],
)
def test_l19_a_newer_save_with_a_workspace_keeps_its_route(
    db: SqliteDatabaseAdapter, older: str | None, newer: str | None
) -> None:
    # One current key per company and provider: the workspace belongs to the key.
    _apply(
        db,
        _save("new", 2, workspace_id=newer),
        _save("old", 1, workspace_id=older),
    )
    assert _route(db) == ("new", _NEW_URL)
    assert _used(db) == ("new", _NEW_URL, "new-model")
