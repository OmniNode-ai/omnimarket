# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_dod_evidence_binds_check_compute``: the check's one command."""

import sys

from omnimarket.nodes.node_dod_evidence_binds_check_compute.handlers.handler_dod_evidence_binds_check import (
    run_command,
)
from omnimarket.nodes.node_dod_evidence_binds_check_compute.runtime_dod_evidence_binds_check import (
    main,
)

if __name__ == "__main__":
    sys.exit(run_command(sys.argv[1:], main))
