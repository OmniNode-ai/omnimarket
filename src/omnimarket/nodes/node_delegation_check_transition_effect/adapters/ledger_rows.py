# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The scan's ledger row source: the bus with the process's own login, or the file or command the overlay names.

A reader that cannot be configured refuses by naming the setting it lacks. The bare class of a configuration error
(``ProtocolConfigurationError``) tells an operator nothing, and a dev lane host logged it every tick.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from datetime import UTC
from typing import Any, cast

from omnimarket.nodes.node_delegation_check_transition_effect.models.model_regression import (
    ModelBusLedgerReadRoute,
)
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    LedgerRouteError,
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


class BusLedgerRowSource:
    """Reads rows over the bus. A failed read is a named error, never an empty answer."""

    def __init__(self, route: ModelBusLedgerReadRoute, query: LedgerQuery) -> None:
        self._route = route
        self._query = query

    def read(self, query: ModelLedgerQuery) -> ModelLedgerRead:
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
