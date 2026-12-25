# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Canonical projection-error classification (OMN-13634 / WS-F Phase 2).

Two divergent projection error paths previously disagreed on what to do with a
failed event:

* ``handler_wiring`` (omnibase_infra): DLQ-and-commit — dropped the event on ANY
  error, including recoverable infra errors (``UndefinedColumn``,
  ``OperationalError``, connection failures). A migration gap therefore looked
  like a bad event and was silently quarantined as "malformed".
* ``BaseProjectionRunner._handle_message`` (omnimarket): re-raise, no DLQ,
  infinite retry on ALL errors — including genuine poison (a malformed payload
  ``ValidationError`` that will never succeed no matter how often it is retried).

This module is the SINGLE source of truth both paths consult so they apply the
same policy. An error is classified into exactly one of:

* :attr:`ProjectionErrorClass.POISON` — the event itself is bad and will never
  project no matter how many times it is retried (a malformed payload). Policy:
  route to the poison DLQ and COMMIT the offset so it is not retried in a hot
  loop. Captured durably on the DLQ, recoverable by correlation_id.
* :attr:`ProjectionErrorClass.RECOVERABLE` — the event is fine but the
  infrastructure is transiently unable to project it (a server error, a
  dropped connection). Policy: do NOT commit the offset and surface a loud
  failure; the message is re-read and retried until the infra catches up.
* :attr:`ProjectionErrorClass.SCHEMA` — the event is fine but the database is
  behind this code: an undefined column or table (SQLSTATE 42703 / 42P01), i.e.
  a migration that has not been applied. Policy: do NOT commit the offset, fail
  the runner's readiness, retry within a short bounded budget (a migration may
  be applying right now) and then exit non-zero naming the missing identifier
  and the migration that adds it. A migration gap lands here, never in POISON
  and never in the unbounded RECOVERABLE retry.

The default for an unrecognised error is RECOVERABLE — the safe direction. A
poison-misclassification drops a real event forever; a recoverable-
misclassification only re-reads a message that may eventually need manual
attention. We never silently drop an error we do not understand.

OMN-15905 addendum: ``asyncpg.exceptions.DataError`` (class-22 data
exceptions — an out-of-range/wrong-typed VALUE, e.g. a string bound to a
TIMESTAMPTZ param) and ``NotNullViolationError`` (a class-23 integrity
violation for a required column the EVENT PAYLOAD failed to supply) are both
POISON, not RECOVERABLE: they describe a property of the event's data, not
of the infrastructure, and retrying the identical payload can never succeed.
``UndefinedColumnError`` (a class-42 syntax/access error — this module's own
canonical "not-yet-applied migration" example) is NOT POISON: the event itself
was fine and the schema heals when the migration lands. It is SCHEMA (see the
2026-10-02 addendum below), not RECOVERABLE either. Do not fold
``UndefinedColumnError`` (or its ``SyntaxOrAccessError`` siblings) into POISON
without re-deriving that tradeoff — see
``test_undefined_column_is_schema_after_data_error_fix``.

OMN-15919 addendum: ``asyncpg.exceptions.InsufficientPrivilegeError``
(SQLSTATE 42501) is ALSO POISON. Postgres raises this exact SQLSTATE/class for
a row-level-security ``WITH CHECK``/``USING`` policy violation ("new row
violates row-level security policy for table ..."), which is what surfaced
live when the RLS tenant GUC and the row's own ``tenant_id`` diverged (the
GUC was stamped from a READ-path default resolver, independently of the
event's real tenant — OMN-15919 fixes the divergence itself; this
classification is the safety net for whatever residual case still trips the
policy). A policy violation is a property of the EVENT's resolved tenant
identity, not of the infrastructure: retrying the identical payload against
the identical (mismatched) tenant context can never succeed, so it must DLQ
like ``DataError``/``NotNullViolationError`` rather than retry forever.
``InsufficientPrivilegeError`` is also raised for a genuine missing-GRANT
misconfiguration (not an RLS mismatch) — that is a systemic infra defect that
would DLQ every event on the affected table, which is the loud, visible
failure mode this classification accepts: a hot silent-retry loop is worse,
and the DLQ is durably inspectable by SQLSTATE/message, unlike a wedged
partition.

OMN-17985 addendum: the three TENANT-IDENTITY refusals are POISON.
``TenantRegistryResolutionError``, ``UnmappedTenantIdentityError`` and
``TenantRequiredError`` all subclass ``ValueError``, and only pydantic's
``ValidationError`` was a POISON type, so every one of them fell through to
the RECOVERABLE default: the offset was never committed, the identical event
was re-read, and the identical refusal was raised again, forever.

That is not hypothetical. From 2026-09-06T11:04Z a
``onex.evt.omnibase-infra.delegation-failed.v1`` record carrying the verified
tenant slug ``operator-ledger-probe`` -- for which ``tenant_registry_mirror``
holds no row -- wedged the delegation writer's nine partitions on onex-dev for
over fourteen hours. Each re-read tore the consumer down and rejoined the
group (~1,600 group generations in sixteen minutes, which a reader mistook for
healthy membership), ``delegation_events`` / ``delegation_shadow_comparisons``
/ ``generation_events`` all held 0 rows, and the pod crash-looped. Evidence:
omninode_infra probe run 34073692873.

Each of these three is a property of the EVENT's identity, not of the
infrastructure, on exactly the ``InsufficientPrivilegeError`` reasoning above:
retrying the identical payload against the identical registry state can never
succeed. ``TenantRegistryResolutionError``'s own class docstring already said
so -- "the projection runner classifies it POISON and routes the event to
quarantine ... Quarantine is the correct terminal state for an unattributable
event" -- the classifier simply never implemented it. Quarantine is not a
drop: the DLQ envelope carries the full typed refusal and the correlation_id,
so the event is replayable once the tenant registry projection catches up,
which is exactly what the refusal text tells the reader to do.

``TenantContextMissingError`` is deliberately NOT reclassified. It is the READ
side, raised when the ``app.tenant_id`` GUC is unset -- a configuration fault
that self-heals when the seam is set, and therefore infrastructure, not the
event. See ``test_read_side_tenant_context_missing_stays_recoverable``.

2026-10-02 addendum (SCHEMA): an undefined column or table used to be
RECOVERABLE, and RECOVERABLE means "retry until the infra catches up". The
dev-lane delegation writer needed ``routed_model`` and ``trace_id`` from
migration ``0052_delegation_events_trace_and_routing.sql`` while the lane
database lacked them. It stayed Docker-healthy and committed nothing for about
2h10m: every retry logged ``column "routed_model" does not exist`` and the
runner's readiness never moved, because ``/ready`` only tested that the consumer
had started. Its general retry budget was also reset every time a healthy
partition projected a message. A missing schema identifier is a lane-database
fault that no amount of re-reading cures, so it is its own class with its own
budget and it gates readiness; see ``BaseProjectionRunner``.
"""

from __future__ import annotations

import re
from enum import StrEnum
from pathlib import Path

import asyncpg
from asyncpg.exceptions import (
    CheckViolationError,
    DataError,
    InsufficientPrivilegeError,
    NotNullViolationError,
    PostgresError,
)
from pydantic import ValidationError

from omnimarket.projection.snapshot_publisher import SnapshotPayloadTooLargeError
from omnimarket.projection.tenant_isolation import (
    TenantRequiredError,
    UnmappedTenantIdentityError,
)
from omnimarket.projection.tenant_registry_resolution import (
    TenantRegistryResolutionError,
)


class ProjectionErrorClass(StrEnum):
    """Classification of a projection-handler failure (OMN-13634)."""

    POISON = "poison"
    SCHEMA = "schema"
    RECOVERABLE = "recoverable"


class PoisonEventError(Exception):
    """Raised by a projection handler to declare an event unprocessable.

    A handler that detects a malformed/poison event OUTSIDE pydantic validation
    (e.g. a required field present but semantically invalid) raises this instead
    of dropping the event, so the unified classifier routes it to the poison
    DLQ. Carrying an explicit poison marker keeps the taxonomy declarative
    rather than relying on string-matching error messages.
    """


class ProjectionSchemaError(RuntimeError):
    """The lane database is behind this code: a column or table is missing.

    Raised by ``BaseProjectionRunner`` for a SCHEMA-class failure. The message
    names the SQLSTATE, the missing identifier and the migration files (when the
    install carries them) that mention it, so the line a reader finds in the
    log, the ``/ready`` body and the process's own traceback all say what to
    apply.
    """

    sqlstate: str
    identifier: str
    migrations: tuple[str, ...]

    def __init__(
        self, sqlstate: str, identifier: str, migrations: tuple[str, ...]
    ) -> None:
        self.sqlstate = sqlstate
        self.identifier = identifier
        self.migrations = migrations
        migration_hint = (
            f"migration files: {', '.join(migrations)}"
            if migrations
            else "no migration file naming it was found in this install"
        )
        super().__init__(
            f'SQLSTATE {sqlstate}: missing identifier "{identifier}"; '
            f"{migration_hint}. The lane database is behind this code; "
            "apply the forward migration, then restart."
        )


def schema_error_from(
    exc: BaseException, migrations_dir: Path | None
) -> ProjectionSchemaError:
    """Name the missing identifier and the migration files that mention it.

    asyncpg does not fill ``column_name`` for an undefined column, so the
    identifier is the first double-quoted token of the server's message
    (``column "routed_model" of relation ... does not exist``,
    ``relation "x" does not exist``).
    """
    sqlstate = str(getattr(exc, "sqlstate", "unknown"))
    match = re.search(r'"([^"]+)"', str(exc))
    identifier = match.group(1) if match is not None else "unknown"
    migrations: tuple[str, ...] = ()
    if migrations_dir is not None and migrations_dir.is_dir() and match is not None:
        pattern = re.compile(rf"\b{re.escape(identifier)}\b")
        migrations = tuple(
            path.name
            for path in sorted(migrations_dir.glob("*.sql"))
            if pattern.search(path.read_text(encoding="utf-8")) is not None
        )
    return ProjectionSchemaError(sqlstate, identifier, migrations)


# Exception types that are always SCHEMA: the database lacks a column or table
# this code needs. Both are PostgresError subclasses (also in _RECOVERABLE_TYPES
# below); classify_projection_error() checks SCHEMA before RECOVERABLE so the
# specific class wins without touching PostgresError's default for every other
# server error.
_SCHEMA_TYPES: tuple[type[BaseException], ...] = (
    asyncpg.exceptions.UndefinedColumnError,
    asyncpg.exceptions.UndefinedTableError,
)

# Exception types that are always RECOVERABLE: an infra/transport/server signal,
# not a property of the event. ``PostgresError`` is the base of every server-side
# SQL error (the OperationalError-equivalent server errors, connection errors)
# and asyncpg ``InterfaceError`` covers pool/driver
# state. ``OSError`` (and its ``ConnectionError`` / ``TimeoutError`` subclasses)
# covers socket-level broker/DB failures.
_RECOVERABLE_TYPES: tuple[type[BaseException], ...] = (
    PostgresError,
    asyncpg.InterfaceError,
    OSError,
    TimeoutError,
)

# Exception types that are always POISON: the event payload is bad.
#
# OMN-27474: ``CheckViolationError`` is POISON for the same reason as
# ``NotNullViolationError``: the row an event builds breaks the table's own
# rule, and the same event builds the same row. Read as RECOVERABLE it held
# the savings writer's one consumer on a single delegation terminal until the
# process exited, so no topic of that writer advanced.
#
# DataError/NotNullViolationError/InsufficientPrivilegeError are ALL
# subclasses of PostgresError (also in _RECOVERABLE_TYPES above) --
# classify_projection_error() checks POISON first, so the more specific
# classification wins for these without touching PostgresError's own
# RECOVERABLE default for every other server error (connection loss, server
# shutdown, undefined column, etc.).
# The three TENANT-IDENTITY refusals (OMN-17985) are listed EXPLICITLY by type,
# never as a bare ``ValueError``. All three subclass it, and widening to that
# base would quarantine every unrecognised value fault -- the opposite of this
# module's "an unknown failure is retried, never silently dropped" default.
# ``TenantContextMissingError`` is a READ-side GUC fault and stays RECOVERABLE.
# OMN-18851: ``SnapshotPayloadTooLargeError`` is POISON, and it is the first
# entry here describing the projection's OWN OUTPUT rather than its input.
# The distinction matters enough to state: every other type above says "this
# event is bad"; this one says "the snapshot this event caused us to build is
# unpublishable". It still belongs in POISON for the same operational reason
# the class exists -- the failure is deterministic, so retrying cannot fix it,
# and the RECOVERABLE default retried it until the writer died.
#
# Quarantining a GOOD source event is acceptable here only because this error
# can only be raised AFTER the row is durably written (the aggregate republish
# is the last step of a successful apply) and because an aggregate snapshot is
# full state, so the next apply republishes it. If a future caller raises this
# from a per-row delta, where the dropped message is that row's only carrier,
# revisit this line rather than inheriting the reasoning.
_POISON_TYPES: tuple[type[BaseException], ...] = (
    ValidationError,
    PoisonEventError,
    DataError,
    NotNullViolationError,
    CheckViolationError,
    InsufficientPrivilegeError,
    TenantRegistryResolutionError,
    UnmappedTenantIdentityError,
    TenantRequiredError,
    SnapshotPayloadTooLargeError,
)


def classify_projection_error(exc: BaseException) -> ProjectionErrorClass:
    """Classify a projection-handler failure as POISON, SCHEMA or RECOVERABLE.

    POISON wins over RECOVERABLE when an exception somehow matches both (it
    cannot today, but the precedence is explicit): a bad payload is bad
    regardless of what surfaced it. Unrecognised errors default to RECOVERABLE
    so an unknown failure is retried, never silently dropped.
    """
    if isinstance(exc, _POISON_TYPES):
        return ProjectionErrorClass.POISON
    if isinstance(exc, _SCHEMA_TYPES):
        return ProjectionErrorClass.SCHEMA
    if isinstance(exc, _RECOVERABLE_TYPES):
        return ProjectionErrorClass.RECOVERABLE
    return ProjectionErrorClass.RECOVERABLE


__all__ = [
    "PoisonEventError",
    "ProjectionErrorClass",
    "ProjectionSchemaError",
    "classify_projection_error",
    "schema_error_from",
]
