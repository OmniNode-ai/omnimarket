# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The cache tally of each board step in the publish status, and the red row for a step whose cache never stores (OMN-26241).

Each step's receipt (hits, misses, stores, source reads, source seconds) goes into the status the dashboard already writes. A step that
stored nothing and read its source counts one empty cycle; a step that stored, or read nothing, resets its count. At the contract's
``red_after_empty_cycles`` in a row the status carries a red row naming the step, so a cache that is on but never keeps an answer
(``stores=0`` for days, unseen until now) shows on the dashboard. The counts persist beside the receipts, so they survive a restart.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from omnimarket.nodes.node_source_read_cache_effect.handlers.cached_source_reader_factory import (
    OWN_CONTRACT,
)
from omnimarket.nodes.node_source_read_cache_effect.handlers.slot_read import (
    declared_runtime_int,
)
from omnimarket.nodes.node_source_read_cache_effect.handlers.tally_receipt_lines import (
    read_tally_receipts,
    receipt_dir,
)

# Beside the receipts and not a receipt: the receipt listing reads only ``*.json``.
STREAK_FILE = "cache-tally-streaks.state"


def _load(path: Path) -> dict[str, int]:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(document, dict):
        return {}
    return {str(k): v for k, v in document.items() if isinstance(v, int)}


def cache_tally_status(
    home: Path, since: datetime, contract_path: Path = OWN_CONTRACT
) -> dict[str, Any]:
    """The status block: ``steps`` (each step's tally and empty-cycle count) and ``red`` (one row per step at the limit)."""
    limit = declared_runtime_int("red_after_empty_cycles", contract_path)
    tallies = read_tally_receipts(home, since, contract_path)
    state_path = receipt_dir(home, contract_path) / STREAK_FILE
    streaks = _load(state_path)
    steps: dict[str, Any] = {}
    red: list[dict[str, Any]] = []
    for step, tally in tallies.items():
        empty = tally.stores == 0 and tally.source_reads > 0
        streaks[step] = streaks.get(step, 0) + 1 if empty else 0
        steps[step] = {
            "hits": tally.hits,
            "misses": tally.misses,
            "stores": tally.stores,
            "source_reads": tally.source_reads,
            "source_seconds": tally.source_seconds,
            "empty_cycles": streaks[step],
        }
        if streaks[step] >= limit:
            red.append(
                {
                    "step": step,
                    "empty_cycles": streaks[step],
                    "detail": (
                        f"{step} stored nothing and read its source for {streaks[step]} cycles in a row"
                    ),
                }
            )
    if tallies:
        try:
            state_path.parent.mkdir(parents=True, exist_ok=True)
            state_path.write_text(json.dumps(streaks, sort_keys=True), encoding="utf-8")
        except OSError:
            pass  # a status that cannot keep its counts still reports this cycle's tally
    return {"steps": steps, "red": red}
