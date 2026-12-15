# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Checks of a reading's route against the host and the ledger, not against the schema alone (OMN-23588).

A reading's route (the cell filter of a source, the read command) is declared in an overlay that is checked for
shape only, so a mis-wired reading printed a generic reason every hour. Two named findings replace it:

- ``route-mis-wired:<source>:cell-<name>``: the source finds no row, yet its lane has a newest row when the cell
  filter is ignored; ``<name>`` is the first filtered cell that row lacks or holds differently.
- ``read-command-binary-absent:<path>``: the read command's executable is not an executable file on this host.

Both read only: a ledger read and a file stat.
"""

from __future__ import annotations

import os
import shlex
from collections.abc import Mapping
from datetime import datetime, timedelta

from omnimarket.nodes.node_reading_writer_effect.overlay import (
    ModelCommandLedgerReadRoute,
    ModelReadingOverlay,
)
from omnimarket.nodes.node_reading_writer_effect.protocols import (
    ModelLedgerQuery,
    ProtocolLedgerRowSource,
)


def mis_wired_sources(
    overlay: ModelReadingOverlay, source: ProtocolLedgerRowSource, now: datetime
) -> tuple[str, ...]:
    """The sources of readable pieces that find no row though their lane has a newest row ignoring the cell filter."""
    found: list[str] = []
    for spec in overlay.pieces:
        for declared in spec.all_sources:
            if not declared.cells or (declared.lane is None and declared.term is None):
                continue
            read = source.read(
                ModelLedgerQuery(
                    since=now - timedelta(seconds=declared.max_age_seconds),
                    until=now,
                    row_type=declared.row_type,
                    lane=declared.lane,
                    term=declared.term,
                )
            )
            if read.error is not None or not read.rows:
                continue
            if any(declared.selects(row) for row in read.rows):
                continue
            newest = max(read.rows, key=lambda row: row.stamp)
            cell = next(
                (
                    name
                    for name, value in declared.cells.items()
                    if newest.cells.get(name) != value
                ),
                None,
            )
            if cell is not None:
                found.append(f"route-mis-wired:{declared.source_id}:cell-{cell}")
    return tuple(found)


def read_command_binary_absent(
    overlay: ModelReadingOverlay, environ: Mapping[str, str]
) -> str | None:
    """The path of the read command's executable when it is not an executable file here, else None."""
    route = overlay.ledger_read
    if not isinstance(route, ModelCommandLedgerReadRoute):
        return None
    value = environ.get(route.command_env, "")
    try:
        words = shlex.split(value)
    except ValueError:
        return None
    if not words:
        return None
    path = words[0]
    if os.path.isfile(path) and os.access(path, os.X_OK):
        return None
    return path
