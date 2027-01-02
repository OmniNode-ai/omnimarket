# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The contract reader starts without loading the hand-over check (OMN-28559).

Each hand-over check starts the reader as a process of its own, so what the reader
imports is paid once per check, out of the check's time limit.
"""

from __future__ import annotations

import subprocess
import sys

import pytest

pytestmark = pytest.mark.unit

_PACKAGE = "omnimarket.nodes.node_rsd_handover_check_effect"


def test_recorded_contract_reader_does_not_load_the_handover_handler() -> None:
    probe = (
        f"import sys, {_PACKAGE}.runtime_rsd_recorded_contract_read\n"
        f"print('{_PACKAGE}.handlers.handler_rsd_handover_check' in sys.modules)\n"
        f"import {_PACKAGE} as package\n"
        "print(package.HandlerRsdHandoverCheck.__name__)\n"
        "print(package.NodeRsdHandoverCheckEffect.__name__)\n"
    )

    done = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, check=True
    )

    assert done.stdout.split() == [
        "False",
        "HandlerRsdHandoverCheck",
        "NodeRsdHandoverCheckEffect",
    ]
