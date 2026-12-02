# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""The ground-truth handler's import stays light enough for the composed boot bound (OMN-24052).

The composed-runtime-boot check is red when one synchronous call holds the kernel's event
loop over the loop-hold bound. Wiring imports every handler on that loop, and this handler
imported the whole work-ledger fold (the work event union and the state node) only to
parse one timestamp. The stamp parser now lives in its own small module.
"""

from __future__ import annotations

import subprocess
import sys

_PROBE = """
import sys
import omnimarket.nodes.node_compaction_ground_truth_compute.handlers.handler_ground_truth  # noqa: F401
heavy = "omnimarket.handlers.work_ledger_fold"
print("LOADED" if heavy in sys.modules else "ABSENT")
"""


def _loaded(probe: str) -> str:
    done = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, check=True
    )
    return done.stdout.strip().splitlines()[-1]


def test_ground_truth_import_does_not_load_the_whole_fold() -> None:
    assert _loaded(_PROBE) == "ABSENT"


def test_positive_control_fold_import_loads_the_fold() -> None:
    probe = (
        "import sys\n"
        "import omnimarket.handlers.work_ledger_fold\n"
        "print('LOADED' if 'omnimarket.handlers.work_ledger_fold' in sys.modules else 'ABSENT')\n"
    )
    assert _loaded(probe) == "LOADED"


def test_parse_stamp_is_one_function_for_both_callers() -> None:
    from omnimarket.handlers.ledger_stamp import parse_stamp as small
    from omnimarket.handlers.work_ledger_fold import parse_stamp as folded

    assert small is folded
    assert small("2026-12-01T20:52:10Z").year == 2026
