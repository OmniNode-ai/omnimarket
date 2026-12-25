# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every landing state file a declared reader reads is a file the mirror pulls (OMN-27594).

The Mac readers read ``~/.local/state/omni/landing``; the lab controller writes that state, and the mirror keeps the two
equal. A file a reader opens that the mirror does not carry stays a frozen copy of the stopped Mac controller, and the
reader reports it as the live state. The readers are derived here, so a new reader or a new key fails this test until the
mirror declares the file.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_host_installer_landing_state_mirror_effect.handlers.handler_landing_state_mirror import (
    APPEND_FILES,
    REPLACE_FILES,
)

pytestmark = [pytest.mark.unit]

NODES = Path(__file__).resolve().parents[3] / "src" / "omnimarket" / "nodes"
OVERLAY = (
    NODES / "node_pr_landing_snapshot_effect" / "snapshot.overlay.cutover.example.yaml"
)
ALARM_SOURCES = (
    NODES / "node_silent_failure_alarm_effect" / "handlers" / "alarm_io.py",
    NODES
    / "node_silent_failure_alarm_effect"
    / "handlers"
    / "handler_silent_failure_alarm.py",
)
OVERLAY_KEYS = (
    "controller_facts_path",
    "controller_ticks_path",
    "controller_decisions_path",
    "controller_sidecar_path",
)
# the alarm reads ``<controller_state_dir> / "<name>.jsonl"``
ALARM_READ = re.compile(r'/\s*"([\w.-]+\.jsonl)"')
# the landing scorecard is a plugin script outside this repository: its one read of the directory is the tick log
SCORECARD_READS = frozenset({"ticks.jsonl"})


def reader_files() -> dict[str, set[str]]:
    overlay = yaml.safe_load(OVERLAY.read_text(encoding="utf-8"))
    return {
        "cutover snapshot overlay": {Path(overlay[key]).name for key in OVERLAY_KEYS},
        "silent failure alarm": {
            name
            for source in ALARM_SOURCES
            for name in ALARM_READ.findall(source.read_text(encoding="utf-8"))
        },
        "landing scorecard": set(SCORECARD_READS),
    }


def test_every_reader_file_is_in_the_mirror_declared_set() -> None:
    readers = reader_files()
    derived = set().union(*readers.values())
    # a positive control: an empty derivation would pass the check below for the wrong reason
    assert {
        "last-facts.json",
        "sidecar.json",
        "ticks.jsonl",
        "decisions.jsonl",
    } <= derived
    declared = set(APPEND_FILES) | set(REPLACE_FILES)
    missing = {
        reader: sorted(files - declared)
        for reader, files in readers.items()
        if files - declared
    }
    assert not missing, (
        f"read by a declared reader, not pulled by the mirror: {missing}"
    )
