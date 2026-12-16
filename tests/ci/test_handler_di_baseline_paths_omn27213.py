# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Keep the handler DI baseline in sync with the renamed probe (OMN-27213)."""

from pathlib import Path

from omnibase_core.nodes.node_handler_di_check_effect.runtime_handler_di_check import (
    run,
)


def test_handler_di_baseline_follows_probe_rename() -> None:
    baseline = ".onex_ratchets/handler_di_baseline.txt"
    probe = "src/omnimarket/nodes/node_baseline_probe_capture"
    exit_code = run(
        [
            "--repo-root",
            str(Path(__file__).resolve().parents[2]),
            "--baseline",
            baseline,
            baseline,  # Check for stale entries as well as uncovered findings.
            f"{probe}/handlers/handler_baseline_capture.py",
            f"{probe}/models/model_baseline.py",
        ]
    )
    assert exit_code == 0
