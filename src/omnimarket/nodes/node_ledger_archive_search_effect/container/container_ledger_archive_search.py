# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The effects this node's handler takes from its container when they are registered."""

from __future__ import annotations

from dataclasses import dataclass, field

from omnimarket.handlers.handler_ledger_day_parquet import HandlerLedgerDayParquet
from omnimarket.protocols.protocol_ledger_day_parquet import ProtocolLedgerDayParquet
from omnimarket.topic_archive.protocols import (
    ProtocolArchiveCipher,
    ProtocolArchiveSink,
)


@dataclass(frozen=True)
class ContainerLedgerArchiveSearch:
    sink: ProtocolArchiveSink
    cipher: ProtocolArchiveCipher
    parquet: ProtocolLedgerDayParquet = field(default_factory=HandlerLedgerDayParquet)
