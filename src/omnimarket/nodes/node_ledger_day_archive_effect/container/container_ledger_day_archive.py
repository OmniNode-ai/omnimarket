# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The effects this node's handler takes from its container when they are registered."""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from omnimarket.handlers.handler_ledger_day_parquet import HandlerLedgerDayParquet
from omnimarket.nodes.node_ledger_day_archive_effect.handlers.handler_ledger_day_rows import (
    HandlerLedgerDayRows,
)
from omnimarket.protocols.protocol_ledger_day_parquet import ProtocolLedgerDayParquet
from omnimarket.protocols.protocol_ledger_day_rows import ProtocolLedgerDayRows
from omnimarket.topic_archive.protocols import (
    ProtocolArchiveCipher,
    ProtocolArchiveSink,
)


@dataclass(frozen=True)
class ContainerLedgerDayArchive:
    sinks: Sequence[ProtocolArchiveSink]
    cipher: ProtocolArchiveCipher
    limit_record: Callable[[str], object]
    clock: Callable[[], dt.datetime]
    source: ProtocolLedgerDayRows = field(default_factory=HandlerLedgerDayRows)
    parquet: ProtocolLedgerDayParquet = field(default_factory=HandlerLedgerDayParquet)
