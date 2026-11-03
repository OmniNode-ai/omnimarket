# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A stand-in ledger writer for the leader-process scenario: appends the rows and records who called it.

Usage: stub_ledger_writer.py <ledger file> <caller log> --append <rows> --timeout <seconds>
"""

from __future__ import annotations

import os
import sys
from pathlib import Path


def main(argv: list[str]) -> int:
    ledger, caller_log = Path(argv[1]), Path(argv[2])
    rows = argv[argv.index("--append") + 1]
    with ledger.open("a", encoding="utf-8") as handle:
        handle.write(rows if rows.endswith("\n") else rows + "\n")
    with caller_log.open("a", encoding="utf-8") as handle:
        handle.write(f"{os.getppid()}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
