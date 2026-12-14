# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The scan's ledger row source: the bus with the process's own login, or the file or command the overlay names.

A reader that cannot be configured refuses by naming the setting it lacks. The bare class of a configuration error
(``ProtocolConfigurationError``) tells an operator nothing, and a dev lane host logged it every tick.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, cast

from omnimarket.nodes.node_delegation_check_transition_effect.models.model_regression import (
    ModelBusLedgerReadRoute,
)
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    LedgerRouteError,
    _matches,
    build_row_source,
    process_environment,
    read_from_answer,
)
from omnimarket.nodes.node_reading_writer_effect.overlay import (
    ModelCommandLedgerReadRoute,
    ModelFileLedgerReadRoute,
)
from omnimarket.nodes.node_reading_writer_effect.protocols import (
    ModelLedgerQuery,
    ModelLedgerRead,
    ProtocolLedgerRowSource,
)

LedgerQuery = Callable[[dict[str, object], float], dict[str, object]]

CONFIGURATION_ERROR = "ProtocolConfigurationError"
_SASL_MECHANISM = "KAFKA_SASL_MECHANISM"
_SASL_LOGIN = ("KAFKA_SASL_USERNAME", "KAFKA_SASL_PASSWORD")


def _bus_query(request: dict[str, object], timeout_s: float) -> dict[str, object]:
    """One read through the platform's ledger query client, with the broker login this process's environment holds."""
    from omnibase_infra.event_bus.models.config import ModelKafkaEventBusConfig
    from omnibase_infra.handlers.handler_work_ledger_query import (
        HandlerWorkLedgerQuery,
    )

    client = HandlerWorkLedgerQuery(ModelKafkaEventBusConfig.default())
    answer = asyncio.run(client.query(cast("Any", request), timeout_s=timeout_s))
    return dict(answer)


@dataclass(frozen=True)
class HeldLedgerRead:
    """One window read and the store watermark it was read at (OMN-27272)."""

    watermark: tuple[str, str]
    newest_row_ts: datetime
    since: datetime
    until: datetime
    read: ModelLedgerRead


HeldLedgerReads = dict[tuple[str, str | None, str | None], HeldLedgerRead]

#: The bus reads held by this process: one entry per row type, lane and term, shared by every scan it runs.
HELD_BUS_READS: HeldLedgerReads = {}


class BusLedgerRowSource:
    """Reads rows over the bus. A failed read is a named error, never an empty answer.

    A window read is held with the store's watermark (newest row time and newest projection time). The next ask
    for the same row type, lane and term whose window starts no earlier asks the store for that watermark with
    a limit-bounded query, which reads one row, and is answered from the held read while the watermark is
    unchanged. The window is read again only when the ledger changed (OMN-27272).
    """

    def __init__(
        self,
        route: ModelBusLedgerReadRoute,
        query: LedgerQuery,
        held: HeldLedgerReads | None = None,
    ) -> None:
        self._route = route
        self._query = query
        self._held: HeldLedgerReads = HELD_BUS_READS if held is None else held

    def _watermark(self) -> tuple[str, str, datetime] | None:
        """The store's newest row time and projection time as one limit-bounded query reads them, else None."""
        try:
            answer = self._query(
                {"query": "rows", "limit": 1}, float(self._route.timeout_seconds)
            )
            fresh = answer.get("freshness")
            if not isinstance(fresh, dict):
                return None
            row_ts = fresh.get("newest_row_ts")
            projected = fresh.get("newest_projected_at")
            if not isinstance(row_ts, str) or not isinstance(projected, str):
                return None
            return row_ts, projected, datetime.fromisoformat(row_ts)
        except (
            Exception
        ):  # boundary: an unreadable watermark means no held read is used
            return None

    def read(self, query: ModelLedgerQuery) -> ModelLedgerRead:
        key = (query.row_type, query.lane, query.term)
        mark = self._watermark()
        held = self._held.get(key)
        if (
            mark is not None
            and held is not None
            and held.watermark == mark[:2]
            and held.since <= query.since
            and mark[2] <= held.until
        ):
            return ModelLedgerRead(
                rows=tuple(r for r in held.read.rows if _matches(r, query))
            )
        answer = self._read_window(query)
        if mark is not None and answer.error is None:
            self._held[key] = HeldLedgerRead(
                mark[:2], mark[2], query.since, query.until, answer
            )
        else:
            self._held.pop(key, None)
        return answer

    def _read_window(self, query: ModelLedgerQuery) -> ModelLedgerRead:
        request: dict[str, object] = {
            "query": "rows",
            "since": query.since.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "until": query.until.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "kinds": [query.row_type],
            "limit": self._route.row_limit,
        }
        if query.lane is not None:
            request["lane"] = query.lane
        if query.term is not None:
            request["term"] = query.term
        try:
            answer = self._query(request, float(self._route.timeout_seconds))
        except (
            Exception
        ) as exc:  # boundary: broker and driver errors must never look empty
            return ModelLedgerRead(error=f"bus-read-failed:{type(exc).__name__}")
        return read_from_answer(answer, query)


class NamedSettingRows:
    """Rows from a reader, with a configuration refusal rewritten to name the setting that configures the reader."""

    def __init__(self, inner: ProtocolLedgerRowSource, setting: str) -> None:
        self._inner = inner
        self._setting = setting

    def read(self, query: ModelLedgerQuery) -> ModelLedgerRead:
        answer = self._inner.read(query)
        if answer.error is not None and answer.error.endswith(CONFIGURATION_ERROR):
            return ModelLedgerRead(
                error=(
                    f"{answer.error}: the reader in {self._setting} was refused for its own configuration "
                    "(no broker login for the lane); point the overlay's ledger_read at the bus route, "
                    "which reads with the process's KAFKA_SASL_USERNAME and KAFKA_SASL_PASSWORD"
                )
            )
        return answer


def resolve_row_source(
    route: ModelFileLedgerReadRoute
    | ModelCommandLedgerReadRoute
    | ModelBusLedgerReadRoute,
    environ: Mapping[str, str] | None = None,
    *,
    query: LedgerQuery | None = None,
) -> ProtocolLedgerRowSource:
    """The row source the overlay's route selects; a setting the route needs and the environment lacks is named."""
    env = process_environment() if environ is None else environ
    if isinstance(route, ModelBusLedgerReadRoute):
        mechanism = env.get(_SASL_MECHANISM, "").strip()
        missing = [name for name in _SASL_LOGIN if not env.get(name, "").strip()]
        if mechanism and missing:
            raise LedgerRouteError(
                f"{' and '.join(missing)} {'is' if len(missing) == 1 else 'are'} not set; "
                f"{_SASL_MECHANISM}={mechanism} needs the lane login, and the overlay's ledger_read route bus reads with it"
            )
        return BusLedgerRowSource(route, query or _bus_query)
    rows = build_row_source(route, env)
    if isinstance(route, ModelCommandLedgerReadRoute):
        return NamedSettingRows(rows, route.command_env)
    return rows
