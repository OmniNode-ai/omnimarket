# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_work_ledger_reader_effect``."""

import os
import sys


def run() -> int:
    # read before the imports below, so a caller that exits while they load is still seen
    caller_pid = os.getppid()
    from omnimarket.nodes.node_work_ledger_reader_effect.runtime_work_ledger_reader import (
        main,
        watch_caller,
    )

    watch_caller(caller_pid)
    return main()


if __name__ == "__main__":
    sys.exit(run())
