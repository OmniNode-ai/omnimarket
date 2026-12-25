# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Reads delegation runs from the contract-declared decisions projection exposure (OMN-19132 AC8).

Every machine's delegation terminals are projected into the one exposure, so this reading does not depend on the
receipts of the host the check runs on. The page is the exposure's newest rows, at its own declared row limit.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime

import httpx
from pydantic import ValidationError

from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_delegation_queue_wait import (
    ModelDelegationPickupPage,
    ModelDelegationPickupRun,
)
from omnimarket.nodes.node_lab_alarm.protocols import (
    DelegationPickupUnreadableError,
)

#: Only rows of this data_source count; experiment and seeded rows are left out.
_REAL = "real"


class HttpDelegationPickupSource:
    """``GET /projection/{exposure}`` on the projection API the settings name."""

    def __init__(
        self,
        *,
        url_reader: Callable[[], str],
        exposure: str,
        tenant: str,
        timeout_seconds: float,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._url_reader = url_reader
        self._exposure = exposure
        self._tenant = tenant
        self._timeout_seconds = timeout_seconds
        self._transport = transport

    def read(self, since: datetime) -> ModelDelegationPickupPage:
        try:
            url = self._url_reader()
        except Exception as exc:  # any settings failure is one fact: no address
            raise DelegationPickupUnreadableError(
                f"projection-address-unread:{type(exc).__name__}"
            ) from None
        try:
            with httpx.Client(
                base_url=url,
                timeout=self._timeout_seconds,
                transport=self._transport,
            ) as client:
                response = client.get(
                    f"/projection/{self._exposure}",
                    params={"tenant": self._tenant},
                )
                if response.status_code != 200:
                    raise DelegationPickupUnreadableError(
                        f"projection-read-http-{response.status_code}"
                    )
                body = response.json()
            rows = body["rows"]
            truncated = bool(body["truncated"])
            written = [datetime.fromisoformat(row["written_at"]) for row in rows]
            runs = tuple(
                ModelDelegationPickupRun(
                    queue_wait_ms=row["queue_wait_ms"], written_at=at
                )
                for row, at in zip(rows, written, strict=True)
                if row["data_source"] == _REAL
            )
            partial = truncated and bool(written) and min(written) >= since
        except (
            httpx.HTTPError,
            KeyError,
            TypeError,
            ValueError,
            ValidationError,
        ) as exc:
            raise DelegationPickupUnreadableError(
                f"projection-read-failed:{type(exc).__name__}"
            ) from None
        return ModelDelegationPickupPage(runs=runs, partial=partial)


class InMemoryDelegationPickupSource:
    """Serves the runs it holds, or refuses with ``unreadable``."""

    def __init__(
        self,
        runs: Sequence[ModelDelegationPickupRun] = (),
        unreadable: str | None = None,
    ) -> None:
        self.runs = tuple(runs)
        self.unreadable = unreadable

    def read(self, since: datetime) -> ModelDelegationPickupPage:
        if self.unreadable is not None:
            raise DelegationPickupUnreadableError(self.unreadable)
        return ModelDelegationPickupPage(runs=self.runs)


__all__ = ["HttpDelegationPickupSource", "InMemoryDelegationPickupSource"]
