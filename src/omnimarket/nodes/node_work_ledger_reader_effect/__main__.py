# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_work_ledger_reader_effect``."""

import os
import sys


def run() -> int:
    # read before the imports below, so a caller that exits while they load is still seen
    caller_pid = os.getppid()
    from omnimarket.nodes.node_work_ledger_reader_effect.handlers.handler_work_ledger_reader import (
        run_process,
    )
    from omnimarket.nodes.node_work_ledger_reader_effect.runtime_work_ledger_reader import (
        main,
    )

    return run_process(caller_pid, main)


if __name__ == "__main__":
    sys.exit(run())
