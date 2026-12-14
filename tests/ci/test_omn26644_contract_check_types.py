# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every check in OMN-26644's contract uses a check_type the dod-verify node runs.

repo-evidence / dod-verify refused the head with "Unknown check_type: 'command_exit_0'",
and the heavy CI that depends on it never started. The supported set is the one the
verifier's own error message names.
"""

from __future__ import annotations

from pathlib import Path

import yaml

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-26644.yaml"
SUPPORTED = {"command", "test_passes", "file_exists", "released"}


def test_every_check_type_is_one_the_verifier_runs() -> None:
    items = yaml.safe_load(CONTRACT.read_text())["dod_evidence"]
    unknown = {
        (item["id"], check["check_type"])
        for item in items
        for check in item["checks"]
        if check["check_type"] not in SUPPORTED
    }
    assert not unknown, f"check types the verifier refuses: {sorted(unknown)}"
