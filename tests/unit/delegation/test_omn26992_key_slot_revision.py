# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Key use picks only the newest committed revision of each key slot (OMN-26992 AC16).

Jonah's ruling on OMN-26992 (2026-12-14T12:16Z): the credential writer keys its
revision by key slot (tenant or sub-tenant, member, provider, key name); the
selector uses the newest revision of each slot and still pools across slots.
For the beta each company holds one slot per provider.

Before this change the selector pooled every unrevoked key of the provider, so
when a customer replaced a key the old one kept serving runs until its
revocation reached the projection. Each test below is one way that happened
(the failure modes listed in the approved spec, 2026-12-14).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from omnimarket.nodes.node_delegation_routing_reducer.tenant_key_selection import (
    BETA_KEY_SLOT,
    TENANT_CREDENTIALS_TABLE,
    _select_pool_secret_ref,
)
from omnimarket.projection.tenant_registry_resolution import (
    TENANT_REGISTRY_MIRROR_TABLE,
)

pytestmark = pytest.mark.unit

_SLUG = "acme"
_UUID = "6f2b1c3e-0d4a-4f5e-9a8b-7c6d5e4f3a2b"
_PROVIDER = "openrouter"
_NOW = datetime(2026, 12, 14, 16, 0, tzinfo=UTC)
_MIRROR = [{"tenant_slug": _SLUG, "tenant_uuid": _UUID}]


class _Reader:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._tables = {
            TENANT_CREDENTIALS_TABLE: rows,
            TENANT_REGISTRY_MIRROR_TABLE: _MIRROR,
        }

    def query(
        self, table: str, filters: dict[str, Any] | None = None
    ) -> list[dict[str, Any]]:
        return [
            dict(r)
            for r in self._tables.get(table, [])
            if all(r.get(k) == v for k, v in (filters or {}).items())
        ]


def _row(
    ref: str,
    *,
    name: str,
    hours_ago: float,
    revision: int | None,
    slot: str | None = BETA_KEY_SLOT,
    tenant: str = _SLUG,
    revoked: bool = False,
    expired: bool = False,
    bound: bool = False,
    workspace: str | None = None,
) -> dict[str, Any]:
    return {
        "api_key_ref": ref,
        "tenant_id": tenant,
        "provider": _PROVIDER,
        "name": name,
        "created_at": _NOW - timedelta(hours=hours_ago),
        "revoked_at": _NOW if revoked else None,
        "expires_at": _NOW - timedelta(minutes=5) if expired else None,
        "bound_host": "h200" if bound else None,
        "workspace_id": workspace,
        "member_id": None,
        "key_slot": slot if revision is not None else None,
        "winner_revision": revision,
    }


def _chosen(rows: list[dict[str, Any]], tenant: str = _SLUG) -> set[str | None]:
    return {
        _select_pool_secret_ref(
            _Reader(rows),
            tenant_id=tenant,
            provider=_PROVIDER,
            overlay_secret_ref=None,
            selector_key=f"corr-{n}",
            now=_NOW,
        )
        for n in range(64)
    }


def test_replaced_key_is_not_used_while_its_revocation_is_still_on_its_way() -> None:
    # Failure modes 1 and 2: the new key (revision 2) has arrived under a new
    # name; the old key (revision 1) is still unrevoked in the projection.
    old = _row("ref-old", name="first", hours_ago=5, revision=1)
    new = _row("ref-new", name="renamed", hours_ago=1, revision=2)
    assert _chosen([old, new]) == {"ref-new"}


def test_a_late_timestamp_or_late_event_does_not_bring_back_the_old_revision() -> None:
    # Failure mode 3: the old key's row landed after the new one, with a later
    # created_at, under the same name. The revision decides, not the clock.
    old_late = _row("ref-old", name="openrouter", hours_ago=0.5, revision=1)
    new = _row("ref-new", name="openrouter", hours_ago=1, revision=2)
    assert _chosen([new, old_late]) == {"ref-new"}
    assert _chosen([old_late, new]) == {"ref-new"}


def test_both_tenant_identity_forms_share_one_slot() -> None:
    # Failure mode 4: rows stamped with the slug and with the registry UUID
    # are one company's keys (OMN-21819), so they compete in one slot.
    old = _row("ref-old", name="first", hours_ago=5, revision=1, tenant=_SLUG)
    new = _row("ref-new", name="renamed", hours_ago=1, revision=2, tenant=_UUID)
    assert _chosen([old, new], tenant=_SLUG) == {"ref-new"}
    assert _chosen([old, new], tenant=_UUID) == {"ref-new"}


def test_keys_saved_before_revisions_are_chosen_exactly_as_before() -> None:
    # Failure mode 6: rows without a revision keep today's newest-per-name
    # pool, so rolling out the reader leaves no company without a key.
    a = _row("ref-a", name="first", hours_ago=5, revision=None)
    b = _row("ref-b", name="second", hours_ago=4, revision=None)
    assert _chosen([a, b]) == {"ref-a", "ref-b"}


def test_a_revisioned_winner_retires_the_unrevisioned_key_it_replaced() -> None:
    # Failure mode 6, second half: the first save after rollout (revision 1)
    # replaces the company's older key, which carries no revision.
    legacy = _row("ref-legacy", name="first", hours_ago=5, revision=None)
    new = _row("ref-new", name="renamed", hours_ago=1, revision=1)
    assert _chosen([legacy, new]) == {"ref-new"}


def test_a_key_saved_by_an_older_writer_after_the_winner_still_answers() -> None:
    # Failure mode 7: the writer is rolled back and saves a key without a
    # revision after the slot's winner. Ignoring it would hide the customer's
    # newest key, so it stays in the pool.
    winner = _row("ref-winner", name="first", hours_ago=5, revision=3)
    after_rollback = _row("ref-rollback", name="renamed", hours_ago=1, revision=None)
    assert "ref-rollback" in _chosen([winner, after_rollback])


def test_two_slots_of_one_provider_both_stay_in_the_pool() -> None:
    # Failure mode 8: a company with two accounts holds two live keys for one
    # provider, one per slot; each slot's newest revision is pooled.
    a_old = _row("ref-a-old", name="team-a", hours_ago=9, revision=1, slot="team-a")
    a_new = _row("ref-a-new", name="team-a", hours_ago=2, revision=2, slot="team-a")
    b = _row("ref-b", name="team-b", hours_ago=3, revision=1, slot="team-b")
    assert _chosen([a_old, a_new, b]) == {"ref-a-new", "ref-b"}


def test_a_save_that_failed_after_publishing_leaves_the_previous_key_answering() -> (
    None
):
    # The writer publishes the new key (revision 2) before it records the
    # winner; when that record fails it revokes the new key. The company must
    # keep its working key (revision 1), not end up with none.
    old = _row("ref-old", name="first", hours_ago=5, revision=1)
    undone = _row("ref-new", name="renamed", hours_ago=1, revision=2, revoked=True)
    assert _chosen([old, undone]) == {"ref-old"}


def test_a_newer_key_that_has_expired_does_not_bring_back_the_old_one() -> None:
    # The old key could not be switched off when it was replaced, and the key
    # that replaced it has expired since. The customer replaced the old key, so
    # the call ends without a key instead of running on it.
    old = _row("ref-old", name="first", hours_ago=5, revision=1)
    legacy = _row("ref-legacy", name="before", hours_ago=9, revision=None)
    new = _row("ref-new", name="renamed", hours_ago=1, revision=2, expired=True)
    assert _chosen([old, new]) == {None}
    assert _chosen([legacy, new]) == {None}
    assert _chosen([new, legacy, old]) == {None}
    # A date that nobody can read counts as expired.
    unreadable = {**new, "expires_at": "soon"}
    assert _chosen([old, unreadable]) == {None}


def test_an_expired_key_holds_back_only_the_older_keys_of_its_own_slot() -> None:
    # Another slot goes on, a third save of the same slot takes over, and an
    # expired key that was undone holds nothing back.
    old = _row("ref-old", name="first", hours_ago=5, revision=1)
    new = _row("ref-new", name="renamed", hours_ago=2, revision=2, expired=True)
    other = _row("ref-b", name="team-b", hours_ago=3, revision=1, slot="team-b")
    third = _row("ref-third", name="third", hours_ago=1, revision=3)
    assert _chosen([old, new, other]) == {"ref-b"}
    assert _chosen([old, new, third]) == {"ref-third"}
    undone = _row(
        "ref-new", name="renamed", hours_ago=2, revision=2, expired=True, revoked=True
    )
    assert _chosen([old, undone]) == {"ref-old"}


def test_a_newer_key_bound_to_one_computer_does_not_bring_back_the_old_one() -> None:
    # The old key could not be switched off when it was replaced. The key that
    # replaced it is bound to one computer, so a routed request cannot use it.
    # The customer replaced the old key all the same: the call ends without one.
    old = _row("ref-old", name="first", hours_ago=5, revision=1)
    legacy = _row("ref-legacy", name="before", hours_ago=9, revision=None)
    bound = _row("ref-bound", name="renamed", hours_ago=1, revision=2, bound=True)
    assert _chosen([old, bound]) == {None}
    assert _chosen([legacy, bound]) == {None}
    assert _chosen([bound, legacy, old]) == {None}
    same_name = {**bound, "name": "first"}
    assert _chosen([old, same_name]) == {None}
    both = {**bound, "expires_at": _NOW - timedelta(minutes=5)}
    assert _chosen([old, both]) == {None}


def test_a_bound_key_holds_back_only_the_older_keys_of_its_own_slot() -> None:
    # Another slot, another provider and another company go on, a third save of
    # the same slot takes over, and a bound key that was undone holds nothing back.
    old = _row("ref-old", name="first", hours_ago=5, revision=1)
    bound = _row("ref-bound", name="renamed", hours_ago=2, revision=2, bound=True)
    other = _row("ref-b", name="team-b", hours_ago=3, revision=1, slot="team-b")
    third = _row("ref-third", name="third", hours_ago=1, revision=3)
    assert _chosen([old, bound, other]) == {"ref-b"}
    assert _chosen([old, bound, third]) == {"ref-third"}
    undone = _row(
        "ref-bound", name="renamed", hours_ago=2, revision=2, bound=True, revoked=True
    )
    assert _chosen([old, undone]) == {"ref-old"}
    elsewhere = {**bound, "provider": "anthropic"}
    assert _chosen([old, elsewhere]) == {"ref-old"}
    stranger = {**bound, "tenant_id": "globex"}
    assert _chosen([old, stranger]) == {"ref-old"}


def test_a_bound_key_without_a_revision_holds_nothing_back() -> None:
    # An operator registers a key of one computer past the writer, so it has no
    # revision. It is never chosen and changes nothing for the other keys, also
    # when it is newer or has the same name.
    bound = _row("ref-bound", name="first", hours_ago=1, revision=None, bound=True)
    saved = _row("ref-saved", name="first", hours_ago=5, revision=1)
    legacy = _row("ref-legacy", name="first", hours_ago=5, revision=None)
    assert _chosen([bound]) == {None}
    assert _chosen([saved, bound]) == {"ref-saved"}
    assert _chosen([legacy, bound]) == {"ref-legacy"}
    revised = _row("ref-bound", name="first", hours_ago=1, revision=1, bound=True)
    assert _chosen([revised]) == {None}
    newer = _row("ref-newer", name="second", hours_ago=0.5, revision=2)
    assert _chosen([revised, newer]) == {"ref-newer"}


@pytest.mark.parametrize(
    ("older", "newer"),
    [(None, "ws-2"), ("ws-1", None), ("ws-1", "ws-2")],
)
def test_a_newer_key_with_another_workspace_holds_back_the_older_key(
    older: str | None, newer: str | None
) -> None:
    # The key API keeps one current key per company and provider and never looks
    # at the workspace, which is a property of the key.
    new = _row("ref-new", name="b", hours_ago=1, revision=2, workspace=newer)
    for revision in (1, None):
        old = _row("ref-old", name="a", hours_ago=5, revision=revision, workspace=older)
        assert _chosen([old, new]) == {"ref-new"}
        assert _chosen([new, old]) == {"ref-new"}


def test_two_workspaces_without_a_revision_both_answer() -> None:
    # An operator stores both past the key API, on purpose: nothing replaced one.
    one = _row("ref-1", name="a", hours_ago=5, revision=None, workspace="ws-1")
    two = _row("ref-2", name="b", hours_ago=1, revision=None, workspace="ws-2")
    plain = _row("ref-plain", name="c", hours_ago=3, revision=None)
    assert _chosen([one, two]) == {"ref-1", "ref-2"}
    assert _chosen([one, two, plain]) == {"ref-1", "ref-2", "ref-plain"}


def test_a_key_stored_after_the_newest_save_still_answers_with_another_workspace() -> (
    None
):
    saved = _row("ref-saved", name="a", hours_ago=5, revision=1, workspace="ws-2")
    later = _row("ref-later", name="b", hours_ago=1, revision=None, workspace="ws-1")
    assert _chosen([saved, later]) == {"ref-saved", "ref-later"}


@pytest.mark.parametrize("newer", [{"bound": True}, {"workspace": "ws-2"}])
def test_a_route_that_names_exactly_the_replaced_key_gets_no_key(
    newer: dict[str, Any],
) -> None:
    # A provider with its own address takes only the key that the route names.
    # Looking at that key alone would hide the newer one that replaced it.
    old = _row("ref-old", name="a", hours_ago=5, revision=1)
    new = _row("ref-new", name="b", hours_ago=1, revision=2, **newer)

    def exact(*rows: dict[str, Any]) -> str | None:
        return _select_pool_secret_ref(
            _Reader(list(rows)),
            tenant_id=_SLUG,
            provider=_PROVIDER,
            overlay_secret_ref="ref-old",
            selector_key="corr-1",
            now=_NOW,
            exact_ref_only=True,
        )

    assert exact(old) == "ref-old"
    assert exact(old, new) is None
