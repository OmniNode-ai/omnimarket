# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which pooled tenant key a routed request runs on, and that key's model.

``omnimarket.routing.tenant_overlay_resolver`` calls these at the same read
that loads the overlay (OMN-20992, OMN-21217) and re-exports every name here.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Protocol, runtime_checkable

from omnimarket.handlers.routing.byok_provider_backends import (
    resolve_byok_provider_backend,
)
from omnimarket.handlers.tenant_identity_forms import sync_tenant_identity_forms
from omnimarket.handlers.tenant_model_candidates import (
    selected_key_models,
    usable_model_list,
)
from omnimarket.projection.tenant_isolation import (
    HOUSE_TENANT_SLUG,
    HOUSE_TENANT_UUID,
)

# The resolver's logger name, so these warnings read exactly as before the move.
logger = logging.getLogger("omnimarket.routing.tenant_overlay_resolver")


@runtime_checkable
class ProtocolTenantOverlayReader(Protocol):
    """Structural protocol satisfied by ``PostgresReadDatabaseAdapter`` and fakes."""

    def query(
        self, table: str, filters: dict[str, object] | None = None
    ) -> list[dict[str, object]]:
        """Return rows from ``table`` matching ``filters``."""
        raise NotImplementedError


#: The tenant's key catalog (node_projection_tenant_credentials, OMN-16316).
#: OMN-20992: the pool the router chooses from. One row per registered key,
#: keyed by ``api_key_ref``, with ``revoked_at`` and (since 0006) ``expires_at``.
TENANT_CREDENTIALS_TABLE = "tenant_inference_credentials"

#: OMN-26992 AC16: the one key slot each company holds per provider in the
#: beta (Jonah, 2026-12-14T12:16Z). Rows saved before slots existed belong to it.
BETA_KEY_SLOT = "provider"


class TenantKeyPoolDeadError(Exception):
    """The pool holds catalogued keys and none is usable (house rung is dead)."""


def _selected_key_model(
    db: ProtocolTenantOverlayReader,
    *,
    tenant_id: str,
    provider: str | None,
    secret_ref: str | None,
    overlay_model: str,
) -> str:
    """Bind a pooled ref to its own choices, keeping unknown keys fail closed.

    No-key overlays retain their distinct credential-absent posture. A house
    overlay with no catalogue entry retains its configured model. A tenant ref
    that cannot prove its own choices keeps that ref and the existing no-model
    sentinel, so the effect refuses it before transport or model discovery.
    """
    return selected_key_models(
        db,
        tenant_id=tenant_id,
        provider=provider,
        secret_ref=secret_ref,
        overlay_model=overlay_model,
    )[0]


def _select_pool_secret_ref(
    db: ProtocolTenantOverlayReader,
    *,
    tenant_id: str,
    provider: str | None,
    overlay_secret_ref: str | None,
    selector_key: str | None,
    now: datetime,
    exact_ref_only: bool = False,
    secret_resolvable: Callable[[str], bool] | None = None,
    raise_on_dead_pool: bool = False,
) -> str | None:
    """Choose the key this request runs on from the tenant's pool (OMN-20992).

    The overlay row names ONE ``secret_ref``: the key registered last, because
    the BYOK bridge overwrites it on every registration. A tenant that holds
    several keys for the routed provider (the company pool, operator ruling
    2026-10-11T16:00:52Z) has them all in ``tenant_inference_credentials``, so
    the choice is made here from that catalog, at the same I/O boundary that
    already read the overlay, and the reducer keeps receiving a plain overlay.

    * Candidates are this tenant's keys for the overlay's provider that are not
      revoked and whose ``expires_at`` is unset or still ahead of ``now``.
      Nothing routes to a lapsed key (ruling 2026-10-11T16:02:35Z).
    * When at least one candidate has a usable model list, those with none are
      dropped (OMN-28362).
    * A key with a ``bound_host`` is not a candidate (OMN-22822). Its value
      lives only in that host's local secret store and the host's own caller
      (the review gateway) reads it there; the shared delegation lane resolves a
      tenant key from the lane secret store, where a host-bound key is never
      written. On the dev lane on 2026-11-04 and 2026-11-05 the h200 review key
      was chosen here for 1,262 delegations, and every one failed with
      "Failed to resolve secret from Infisical". With a revision it still holds
      back the older keys of its slot (OMN-26992 AC16).
    * With ``selector_key`` (the request's correlation id) the choice is a hash
      of it over the candidates sorted by ref: stable for one request, spread
      across the pool over many, and independent of the order a read returns.
    * Without one, the overlay's own ref is kept while it is a candidate.
    * With ``secret_resolvable`` (OMN-26043, operator ruling 2026-11-28T21:48:49Z)
      a live key whose secret cannot be resolved is skipped: the hash's own
      pick is tried first and the next live keys after it in sorted order are
      tried until one resolves, so a failing key never ends the run while a
      sibling key of the same provider works. The pool stays the customer's own
      provider: when no live key resolves the result is ``None`` and the call
      fails closed.
    * With ``raise_on_dead_pool`` (the house tenant, OMN-26043, operator rulings
      2026-11-28T21:54:27Z and 2026-11-29T00:24:56Z) a pool with catalogued keys
      and none usable raises :class:`TenantKeyPoolDeadError` without a warning, so the
      caller drops that dead rung and the next live one answers. Only a
      customer's own-key session keeps failing closed.
    * Catalogued keys with none live: ``None``. The row is kept, so the tenant
      fails closed at the effect boundary instead of falling back to a house
      key (OMN-17372 ruling 3).
    * No catalogued keys at all (a house overlay row, OMN-19186), no provider on
      the row, or an unreadable catalog: the overlay's ref is returned as read,
      which is exactly the behaviour before the pool existed. An unreadable
      catalog is logged; the provider still refuses a lapsed key, so the cost
      of not filtering here is one failed call, not a call on someone else's
      key.
    """
    if not provider:
        return overlay_secret_ref
    backend = resolve_byok_provider_backend(provider)
    exact_ref_only = exact_ref_only or bool(
        backend and backend.endpoint_from_registration
    )
    try:
        # OMN-21819: the pool spans rows stamped with either of the tenant's
        # forms (name or registry UUID); a failed read of either is a failed read.
        catalogued = [
            row
            for tenant_form in sync_tenant_identity_forms(db, tenant_id)
            for row in db.query(
                TENANT_CREDENTIALS_TABLE,
                filters={"tenant_id": tenant_form, "provider": provider},
            )
        ]
        # A missing or malformed primary key means the catalog could not be
        # read as credentials, not that every registered key has expired.
        # Keep this schema failure inside the existing read-error boundary.
        for row in catalogued:
            ref = row["api_key_ref"]
            if not isinstance(ref, str) or not ref.strip():
                raise ValueError("tenant key catalog contains an invalid api_key_ref")
    except Exception:
        logger.warning(
            "tenant key pool read failed for tenant_id=%s provider=%s; routing "
            "on the overlay's own key without pool selection",
            tenant_id,
            provider,
            exc_info=True,
        )
        return None if exact_ref_only else overlay_secret_ref
    if not catalogued:
        return None if exact_ref_only else overlay_secret_ref
    candidates = _newest_per_name(
        [
            row
            for row in _newest_revision_per_slot(
                [
                    row
                    for row in catalogued
                    if row.get("api_key_ref") and row.get("revoked_at") is None
                ]
            )
            # After the newest revision is known: an expired key or one bound to
            # a host is never used here, and the older key that it replaced does
            # not come back either.
            if _not_expired(row.get("expires_at"), now)
            if not row.get("bound_host")
            if not exact_ref_only or row.get("api_key_ref") == overlay_secret_ref
        ]
    )
    live = sorted(
        str(row["api_key_ref"])
        for row in _drop_modelless(candidates, tenant_id=tenant_id, provider=provider)
    )
    if not live:
        if raise_on_dead_pool:
            raise TenantKeyPoolDeadError(provider)
        logger.warning(
            "tenant key pool has no live key: tenant_id=%s provider=%s "
            "catalogued=%d; the route is kept with no key so the call fails "
            "closed",
            tenant_id,
            provider,
            len(catalogued),
        )
        return None
    if selector_key is None:
        start = live.index(overlay_secret_ref) if overlay_secret_ref in live else 0
    else:
        digest = hashlib.sha256(selector_key.encode("utf-8")).digest()
        start = int.from_bytes(digest[:8], "big") % len(live)
    if secret_resolvable is None:
        return live[start]
    for offset in range(len(live)):
        ref = live[(start + offset) % len(live)]
        if secret_resolvable(ref):
            if offset:
                logger.warning(
                    "tenant key pool skipped %d key(s) with no resolvable "
                    "secret: tenant_id=%s provider=%s",
                    offset,
                    tenant_id,
                    provider,
                )
            return ref
    if raise_on_dead_pool:
        raise TenantKeyPoolDeadError(provider)
    logger.warning(
        "tenant key pool has no key with a resolvable secret: tenant_id=%s "
        "provider=%s live=%d; the route is kept with no key so the call fails "
        "closed",
        tenant_id,
        provider,
        len(live),
    )
    return None


def _drop_modelless(
    rows: list[dict[str, object]], *, tenant_id: str, provider: str
) -> list[dict[str, object]]:
    """Drop keys with no usable model list when another key has one (OMN-28362).

    Picking one would refuse the request ``BYOK_MODEL_NOT_CHOSEN``. When no key
    has a usable list the rows are returned unchanged, so that refusal stands.
    """
    usable = [row for row in rows if usable_model_list(row.get("models"))]
    if not usable:
        return rows
    if len(usable) < len(rows):
        logger.warning(
            "tenant key pool skipped %d key(s) with no chosen model: "
            "tenant_id=%s provider=%s",
            len(rows) - len(usable),
            tenant_id,
            provider,
        )
    return usable


def _created_at(value: object) -> datetime | None:
    if isinstance(value, datetime):
        stamp = value
    else:
        try:
            stamp = datetime.fromisoformat(str(value))
        except ValueError:
            return None
    return stamp if stamp.tzinfo is not None else stamp.replace(tzinfo=UTC)


def _newest_per_name(rows: list[dict[str, object]]) -> list[dict[str, object]]:
    """Keep only the newest live key of each name (OMN-26730).

    Registering a key again under the same name replaces the earlier one: the
    customer's latest registration is the one whose model they chose. Without
    this the pool spread requests over every live registration and an older key
    answered on its own, now unchosen, model. Keys of different names stay
    pooled, and a row with no readable ``created_at`` is never superseded.
    """
    newest: dict[str, datetime] = {}
    for row in rows:
        stamp = _created_at(row.get("created_at"))
        name = row.get("name")
        if (
            stamp is not None
            and isinstance(name, str)
            and name
            and (name not in newest or stamp > newest[name])
        ):
            newest[name] = stamp
    kept = []
    for row in rows:
        stamp = _created_at(row.get("created_at"))
        name = row.get("name")
        if (
            stamp is not None
            and isinstance(name, str)
            and name
            and stamp < newest[name]
        ):
            continue
        kept.append(row)
    return kept


def _key_slot(row: dict[str, object]) -> tuple[str, str]:
    """The slot a key fills (OMN-26992 AC16): member and slot name.

    The tenant and provider are already fixed by the catalog read. A company has
    one current key per provider, as in the key API: the workspace is a property
    of the key, so a newer key with another workspace replaces the older one. A
    row saved before slots existed has none recorded and belongs to the beta slot.
    """
    return (
        str(row.get("member_id") or ""),
        str(row.get("key_slot") or BETA_KEY_SLOT),
    )


def _winner_revision(row: dict[str, object]) -> int | None:
    value = row.get("winner_revision")
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    try:
        return int(str(value))
    except ValueError:
        return None


def _newest_revision_per_slot(rows: list[dict[str, object]]) -> list[dict[str, object]]:
    """Keep only each slot's newest committed revision (OMN-26992 AC16).

    Jonah's ruling (OMN-26992, 2026-12-14T12:16Z): the writer commits a
    revision per key slot and the selector uses the newest revision of each
    slot, still pooling across slots. A replaced key is dropped here while its
    revocation is still on its way to this projection, and a late event or a
    late timestamp cannot bring it back, because the revision decides, not the
    clock. Revoked keys are not compared: the writer publishes a new key before
    it records the winner, and if that record fails it revokes the new key, so
    the previous revision must answer again rather than leave the company with
    no key (spec: a failed candidate write never takes away a working key). A
    replaced key is retired by the writer right after its replacement commits.
    An expired key and a key bound to one host are compared, so the caller drops
    both only after this: the customer replaced the older key, and a newer one
    that cannot be used does not bring it back.

    Rows with no revision (saved before revisions existed, or by an older
    writer) keep today's rules: in a slot with no revisioned row they all stay;
    in a slot that has one, only those saved after its winner stay, so a writer
    rollback never hides the customer's newest key.
    """
    winners: dict[tuple[str, str], tuple[int, datetime | None]] = {}
    for row in rows:
        revision = _winner_revision(row)
        if revision is None or not row.get("api_key_ref"):
            continue
        slot = _key_slot(row)
        if slot not in winners or revision > winners[slot][0]:
            winners[slot] = (revision, _created_at(row.get("created_at")))
    if not winners:
        return rows
    kept = []
    for row in rows:
        slot = _key_slot(row)
        if slot not in winners:
            kept.append(row)
            continue
        top, top_created = winners[slot]
        revision = _winner_revision(row)
        if revision is not None:
            if revision == top:
                kept.append(row)
            continue
        stamp = _created_at(row.get("created_at"))
        if stamp is not None and top_created is not None and stamp > top_created:
            kept.append(row)
    return kept


def _not_expired(value: object, now: datetime) -> bool:
    """``True`` for an undated key or one whose expiry is still ahead of ``now``.

    Postgres returns a ``datetime``; the local SQLite store returns ISO text.
    A stored value that parses as neither is treated as expired: a date nobody
    can read cannot prove the key still works.
    """
    if value is None:
        return True
    if isinstance(value, datetime):
        expires_at = value
    else:
        try:
            expires_at = datetime.fromisoformat(str(value))
        except ValueError:
            return False
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=UTC)
    return expires_at > now


_HOUSE_TENANT_FORMS = frozenset({HOUSE_TENANT_SLUG, str(HOUSE_TENANT_UUID)})


def _select_pool_key_and_models(
    db: ProtocolTenantOverlayReader,
    *,
    tenant_id: str,
    provider: str | None,
    overlay_secret_ref: str | None,
    overlay_model: str,
    selector_key: str | None,
    now: datetime | None,
    secret_resolvable: Callable[[str], bool] | None,
) -> tuple[str | None, tuple[str, ...]] | None:
    """Pick the pooled key and its models, or ``None`` to drop the house rung.

    OMN-26043 (operator rulings 2026-11-28T21:54:27Z and 2026-11-29T00:24:56Z):
    the house tenant whose pool has no usable key returns ``None`` so the next
    live rung answers. A customer's own-key session keeps failing closed.
    """
    try:
        secret_ref = _select_pool_secret_ref(
            db,
            tenant_id=tenant_id,
            provider=provider,
            overlay_secret_ref=overlay_secret_ref,
            selector_key=selector_key,
            now=now if now is not None else datetime.now(UTC),
            secret_resolvable=secret_resolvable,
            raise_on_dead_pool=tenant_id in _HOUSE_TENANT_FORMS,
        )
    except TenantKeyPoolDeadError:
        logger.info(
            "house tenant overlay for provider=%s skipped: its key pool has no "
            "usable key",
            provider,
        )
        return None
    models = selected_key_models(
        db,
        tenant_id=tenant_id,
        provider=provider,
        secret_ref=secret_ref,
        overlay_model=overlay_model,
    )
    return secret_ref, models
