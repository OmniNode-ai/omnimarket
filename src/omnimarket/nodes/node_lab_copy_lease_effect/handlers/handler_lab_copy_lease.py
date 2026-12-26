# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One pass over the lab test copies.

A copy is a namespace that carries a lease holder; any other namespace is never read further or
written. A copy is switched off only when it carries a lease that expired, the ledger was read and shows
no HOLD on it, its use was read and shows none, and its host-folder volumes are pinned. Any
reading that fails leaves the copy alone. Nothing is deleted: replicas go to zero and CronJobs
are suspended, with what they were recorded on the namespace first.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from omnimarket.handlers.ledger_rows_unreadable_error import LedgerRowsUnreadableError
from omnimarket.nodes.node_lab_copy_lease_effect.handlers.copy_reading import (
    active_cronjobs,
    cluster_use,
    running_workloads,
    unpinned_volume,
)
from omnimarket.nodes.node_lab_copy_lease_effect.handlers.kube_api import (
    KubeUnreadableError,
    ProtocolLabCopyKube,
)
from omnimarket.nodes.node_lab_copy_lease_effect.handlers.ledger_reading import (
    live_hold,
    named_since,
    parse_stamp,
    parsed_rows,
)
from omnimarket.nodes.node_lab_copy_lease_effect.models import (
    EnumLabCopyAction,
    ModelLabCopyLeaseRequest,
    ModelLabCopyLeaseResult,
    ModelLabCopyLeaseSettings,
    ModelLabCopyVerdict,
)

LEASE_HOLDER = "onex.ai/lease-holder"
LEASE_RENEWED = "onex.ai/lease-renewed-at"
LEASE_SCALED = "onex.ai/lease-scaled-at"
LEASE_RESTORE = "onex.ai/lease-restore"

#: The rows of the given kinds (all when empty) since the given time.
RowsSource = Callable[[datetime, Sequence[str]], Sequence[str]]


def _stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class _Ledger:
    """One pass's two reads. None is a read that failed."""

    holds: Sequence[Any] | None
    recent: Sequence[Any] | None


class HandlerLabCopyLease:
    """Judge each copy and, with ``execute``, apply the decision."""

    def __init__(
        self,
        *,
        kube: ProtocolLabCopyKube,
        rows: RowsSource,
        settings: ModelLabCopyLeaseSettings,
        clock: Callable[[], datetime],
    ) -> None:
        self._kube = kube
        self._rows = rows
        self._settings = settings
        self._clock = clock

    def handle(self, request: ModelLabCopyLeaseRequest) -> ModelLabCopyLeaseResult:
        now = self._clock()
        copies = {
            str(n["metadata"]["name"]): n["metadata"]
            for n in self._kube.namespaces()
            if LEASE_HOLDER in (n["metadata"].get("annotations") or {})
        }
        if request.namespace is not None:
            if request.namespace not in copies:
                raise ValueError(
                    f"{request.namespace} carries no lease; apply it with a holder first"
                )
            copies = {request.namespace: copies[request.namespace]}
        if request.operation == "renew":
            namespace = str(request.namespace)
            self._kube.annotate(
                namespace,
                {LEASE_HOLDER: request.holder, LEASE_RENEWED: _stamp(now)},
            )
            verdict = ModelLabCopyVerdict(
                namespace=namespace,
                action=EnumLabCopyAction.RENEWED,
                holder=request.holder,
                expires_at=self._expiry(now),
                applied=True,
            )
            return ModelLabCopyLeaseResult(copies=(verdict,))
        ledger = self._read_ledger(now)
        return ModelLabCopyLeaseResult(
            copies=tuple(
                self._judge(name, meta, ledger, now, request.execute)
                for name, meta in sorted(copies.items())
            )
        )

    def _expiry(self, renewed: datetime) -> str:
        return _stamp(renewed + timedelta(seconds=self._settings.lease_ttl_seconds))

    def _read_ledger(self, now: datetime) -> _Ledger:
        holds: Sequence[Any] | None = None
        recent: Sequence[Any] | None = None
        try:
            rows = parsed_rows(
                self._rows(
                    now - timedelta(hours=self._settings.hold_window_hours),
                    ("HOLD", "RELEASE", "CLAIM"),
                )
            )
            # Positive control: a window with no CLAIM row is not a read of the ledger.
            if any(row.row_type == "CLAIM" for row in rows):
                holds = rows
            recent = parsed_rows(
                self._rows(
                    now - timedelta(seconds=self._settings.idle_window_seconds), ()
                )
            )
        except LedgerRowsUnreadableError:
            pass
        return _Ledger(holds=holds, recent=recent)

    def _judge(
        self,
        namespace: str,
        meta: dict[str, Any],
        ledger: _Ledger,
        now: datetime,
        execute: bool,
    ) -> ModelLabCopyVerdict:
        annotations = meta.get("annotations") or {}
        holder = annotations.get(LEASE_HOLDER)
        renewed = parse_stamp(annotations.get(LEASE_RENEWED))

        def verdict(
            action: EnumLabCopyAction,
            detail: str = "",
            switched: Sequence[str] = (),
            applied: bool = False,
        ) -> ModelLabCopyVerdict:
            return ModelLabCopyVerdict(
                namespace=namespace,
                action=action,
                detail=detail,
                holder=holder,
                created_at=meta.get("creationTimestamp"),
                expires_at=None if renewed is None else self._expiry(renewed),
                switched=tuple(switched),
                applied=applied,
            )

        if not holder or renewed is None:
            return verdict(
                EnumLabCopyAction.UNLEASED, "no lease: its holder must be asked"
            )
        record: dict[str, int] = json.loads(annotations.get(LEASE_RESTORE) or "{}")
        live = now < renewed + timedelta(seconds=self._settings.lease_ttl_seconds)
        scaled_at = parse_stamp(annotations.get(LEASE_SCALED))
        try:
            if live and record and scaled_at is not None and renewed > scaled_at:
                if execute:
                    self._restore(namespace, record)
                return verdict(
                    EnumLabCopyAction.RESTORE, switched=tuple(record), applied=execute
                )
            if live:
                return verdict(EnumLabCopyAction.LEASE_LIVE)
            if ledger.holds is None:
                return verdict(EnumLabCopyAction.HOLD_UNREADABLE)
            held = live_hold(
                ledger.holds, namespace, self._settings.cluster_hold_surfaces, now
            )
            if held is not None:
                return verdict(EnumLabCopyAction.HELD, held)
            try:
                workloads = running_workloads(self._kube, namespace, self._settings)
                cronjobs = active_cronjobs(self._kube, namespace)
                if not workloads and not cronjobs:
                    return verdict(EnumLabCopyAction.ALREADY_OFF)
                if ledger.recent is None:
                    return verdict(EnumLabCopyAction.USE_UNREADABLE, "ledger")
                since = now - timedelta(seconds=self._settings.idle_window_seconds)
                used = named_since(ledger.recent, namespace, since) or cluster_use(
                    self._kube, namespace, workloads, since, self._settings
                )
                if used is not None:
                    return verdict(EnumLabCopyAction.IN_USE, used)
                unpinned = unpinned_volume(self._kube, namespace, workloads)
            except KubeUnreadableError as exc:
                return verdict(EnumLabCopyAction.USE_UNREADABLE, str(exc))
            if unpinned is not None:
                return verdict(
                    EnumLabCopyAction.VOLUME_UNPINNED,
                    f"claim {unpinned} has no node pin",
                )
            switched = [*workloads, *(f"cronjobs/{name}" for name in cronjobs)]
            if execute:
                before = {
                    key: int(item["spec"].get("replicas", 1))
                    for key, item in workloads.items()
                } | {f"cronjobs/{name}": 0 for name in cronjobs}
                self._switch_off(namespace, record | before, before, now)
            return verdict(
                EnumLabCopyAction.SCALE_TO_ZERO, switched=switched, applied=execute
            )
        except KubeUnreadableError as exc:
            return verdict(EnumLabCopyAction.WRITE_FAILED, str(exc))

    def _switch_off(
        self,
        namespace: str,
        record: dict[str, int],
        now_running: dict[str, int],
        now: datetime,
    ) -> None:
        # The undo record goes first, so a pass cut short can still be put back.
        self._kube.annotate(
            namespace,
            {
                LEASE_RESTORE: json.dumps(record, sort_keys=True),
                LEASE_SCALED: _stamp(now),
            },
        )
        # CronJobs first: one must not recreate work while the workloads go down.
        for key in sorted(now_running, key=lambda k: not k.startswith("cronjobs/")):
            plural, name = key.split("/", 1)
            if plural == "cronjobs":
                self._kube.suspend(namespace, name, True)
            else:
                self._kube.scale(namespace, plural, name, 0)

    def _restore(self, namespace: str, record: dict[str, int]) -> None:
        for key, replicas in record.items():
            plural, name = key.split("/", 1)
            if plural == "cronjobs":
                self._kube.suspend(namespace, name, False)
            else:
                self._kube.scale(namespace, plural, name, replicas)
        self._kube.annotate(namespace, {LEASE_RESTORE: None, LEASE_SCALED: None})
