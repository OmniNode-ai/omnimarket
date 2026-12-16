# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Real backend: the record a narrowed selection is weighed by (OMN-26620).

The shard planner (``scripts/ci/merge_test_durations.py read_record``,
OMN-23537) reads the main durations file and the per-file entries under
``<stem>.d/``, the main file winning. The selector's estimate reads the same
record, so a test file recorded only in its own entry is weighed by its
recorded seconds instead of the untimed charge. The policy calibration still
reads the main file alone (``SourceDurationsFile``).
"""

from __future__ import annotations

from pathlib import Path

from omnimarket.nodes.node_test_selection_selector_compute.adapters.source_durations_file import (
    SourceDurationsFile,
)


class SourceDurationsRecord:
    def read(self, repo_root: str, durations_path: str) -> dict[str, float] | None:
        main = SourceDurationsFile().read(repo_root, durations_path)
        if main is None:
            return None
        record = Path(repo_root) / durations_path
        merged: dict[str, float] = {}
        for entry in sorted(record.parent.glob(f"{record.stem}.d/*.json")):
            seconds = SourceDurationsFile().read(str(entry.parent), entry.name)
            if seconds is None:
                return None
            merged.update(seconds)
        merged.update(main)
        return merged
