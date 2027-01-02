# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ledger archive and search handlers, each run on a test's own effects."""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from omnimarket.handlers.handler_ledger_day_parquet import HandlerLedgerDayParquet
from omnimarket.models.ledger_day_archive import (
    ModelLedgerArchiveRequest,
    ModelLedgerArchiveResult,
    ModelLedgerArchiveSearchRequest,
    ModelLedgerArchiveSearchResult,
)
from omnimarket.nodes.node_ledger_archive_search_effect.container.container_ledger_archive_search import (
    ContainerLedgerArchiveSearch,
)
from omnimarket.nodes.node_ledger_archive_search_effect.handlers.handler_ledger_archive_search import (
    HandlerLedgerArchiveSearch,
)
from omnimarket.nodes.node_ledger_day_archive_effect.container.container_ledger_day_archive import (
    ContainerLedgerDayArchive,
)
from omnimarket.nodes.node_ledger_day_archive_effect.handlers.handler_ledger_day_archive import (
    HandlerLedgerDayArchive,
)


@dataclass(frozen=True)
class Archive:
    bound: ContainerLedgerDayArchive

    def handle(self, request: ModelLedgerArchiveRequest) -> ModelLedgerArchiveResult:
        return HandlerLedgerDayArchive().run(request, self.bound)


@dataclass(frozen=True)
class Search:
    bound: ContainerLedgerArchiveSearch

    def handle(
        self, request: ModelLedgerArchiveSearchRequest
    ) -> ModelLedgerArchiveSearchResult:
        return HandlerLedgerArchiveSearch().run(request, self.bound)


def archive_container(
    *,
    source: Any,
    sinks: list[Any],
    cipher: Any,
    limit_record: Callable[[str], object],
    clock: Callable[[], dt.datetime],
    parquet: Any = None,
) -> Archive:
    return Archive(
        ContainerLedgerDayArchive(
            sinks=sinks,
            cipher=cipher,
            limit_record=limit_record,
            clock=clock,
            source=source,
            parquet=parquet or HandlerLedgerDayParquet(),
        )
    )


def search_container(*, sink: Any, cipher: Any) -> Search:
    return Search(ContainerLedgerArchiveSearch(sink=sink, cipher=cipher))
