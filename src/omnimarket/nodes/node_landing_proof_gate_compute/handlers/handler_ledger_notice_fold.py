# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Fold ledger rows into the notices still open on one change."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from omnimarket.models.work_ledger_query import ModelWorkLedgerRowRecord
from omnimarket.nodes.node_landing_proof_gate_compute.models.model_ledger_notice_fold import (
    NOTICE_TYPES,
    ROW_RE,
    ModelLedgerNoticeFold,
    ModelLedgerNoticeFoldRequest,
)
from omnimarket.nodes.node_landing_proof_gate_compute.models.model_proof_gate import (
    ModelLedgerNotice,
    ModelProofGatePolicy,
)


class HandlerLedgerNoticeFold:
    """A complete bus window, including releases without a pull request, or None if unread."""

    def handle(self, request: ModelLedgerNoticeFoldRequest) -> ModelLedgerNoticeFold:
        return ModelLedgerNoticeFold(
            notices=self.open_notices_of(
                request.policy,
                request.rows,
                lambda: request.at,
                request.repo,
                request.number,
            )
        )

    @staticmethod
    def open_notices_of(
        policy: ModelProofGatePolicy,
        rows_read: tuple[ModelWorkLedgerRowRecord, ...] | None,
        now: Callable[[], datetime],
        repo: str,
        number: int,
    ) -> tuple[ModelLedgerNotice, ...] | None:
        if rows_read is None:
            return None
        rows: list[tuple[str, str, str]] = []
        for item in rows_read:
            if not isinstance(item, ModelWorkLedgerRowRecord):
                return None
            first, separator, continuation = item.raw_row.partition("\n")
            match = ROW_RE.match(first)
            if not match or match[2] != item.row_type or item.text != first:
                return None
            rows.append((match[1], match[2], match[3] + separator + continuation))
        return HandlerLedgerNoticeFold.fold_notices(policy, repo, number, rows, now())

    @staticmethod
    def cells(text: str) -> dict[str, str]:
        found: dict[str, str] = {}
        for cell in text.split(" | "):
            m = re.match(r"^\s*([a-z_]+)=(.*)$", cell)
            if m:
                found.setdefault(m[1], m[2].strip())
        return found

    @staticmethod
    def fold_notices(
        policy: ModelProofGatePolicy,
        repo: str,
        number: int,
        rows: list[tuple[str, str, str]],
        at: datetime,
    ) -> tuple[ModelLedgerNotice, ...]:
        """Fold all release references before selecting notices of the requested change."""
        ref = re.compile(policy.pr_ref.format(repo=re.escape(repo), number=number))
        phrase = re.compile(policy.do_not_land)
        now = at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        released = {
            c["re"]
            for _ts, t, text in rows
            if t == "RELEASE"
            and (c := HandlerLedgerNoticeFold.cells(text)).get("re")
            and (not c.get("pr") or ref.search(c["pr"]))
        }
        found: list[ModelLedgerNotice] = []
        for ts, rtype, text in rows:
            if rtype not in NOTICE_TYPES or not ref.search(text):
                continue
            c = HandlerLedgerNoticeFold.cells(text)
            row_id = c.get("id") or f"{ts}-{c.get('lane', '')}"
            until = c.get("until", "")
            if rtype == "HOLD":
                if row_id in released or (until and until < now):
                    continue
            elif not phrase.search(text) or row_id in released:
                continue
            found.append(ModelLedgerNotice(row_id=row_id, rtype=rtype, ts=ts))
        return tuple(found)


@dataclass(frozen=True)
class LedgerRowsReader:
    """A complete bus window, including releases without a pull request, or None if unread."""

    policy: ModelProofGatePolicy
    rows: tuple[ModelWorkLedgerRowRecord, ...] | None
    now: Callable[[], datetime]

    def open_notices(
        self, repo: str, number: int
    ) -> tuple[ModelLedgerNotice, ...] | None:
        return HandlerLedgerNoticeFold.open_notices_of(
            self.policy, self.rows, self.now, repo, number
        )
