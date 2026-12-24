# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Run a module with the work-ledger reader answering from a fixture file (OMN-28261).

``python -m tests.helpers.run_with_file_rows <module> <rows-file> [args...]`` replaces the rows read before
the module is imported, so a command line a test runs as a process needs no broker.
"""

from __future__ import annotations

import runpy
import sys
from pathlib import Path

from omnimarket.handlers import ledger_rows_via_node
from tests.helpers.file_rows_reader import FileRowsReader

if __name__ == "__main__":
    module, rows_file, *arguments = sys.argv[1:]
    ledger_rows_via_node.read_ledger_rows_range_via_node = FileRowsReader(  # type: ignore[assignment]
        Path(rows_file)
    )
    sys.argv = [module, *arguments]
    runpy.run_module(module, run_name="__main__", alter_sys=True)
