# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-19998: the core 0.47.85 test-compat evidence runs one test file per check.

The hosted verifier kills a check at its 30 s per-check ceiling and reads that as
an unevaluated check, which fails repo-evidence / dod-verify. The item that bound
six test files in one command ran past the ceiling; each file is its own item now.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-19998.yaml"
PREFIX = "dod-omn19998-core-compat-"
DOGFOOD = "tests/test_market_node_runtime_dogfood.py"
COMPAT_FILES = (
    "tests/agent_performance_review/test_preflight.py",
    "tests/nodes/node_mcp_server_effect/test_handler_mcp_registry_projection_rows.py",
    "tests/unit/cli/test_local_recheck_omn26620.py",
    "tests/unit/cli/test_tenant_cli_help_through_installed_entry.py",
    "tests/unit/nodes/node_onex_setup_effect/test_hidden_command_messages_omn25070.py",
    "tests/test_market_node_runtime_dogfood.py",
)


def _compat_items() -> list[dict]:
    doc = yaml.safe_load(CONTRACT.read_text())
    return [e for e in doc["dod_evidence"] if str(e["id"]).startswith(PREFIX)]


def _files(item: dict) -> list[str]:
    return [
        f
        for c in item["checks"]
        for f in re.findall(r"tests/\S+?\.py", c["check_value"])
    ]


def test_every_compat_item_names_exactly_one_test_file() -> None:
    items = _compat_items()
    assert items, "no compat items found"
    for item in items:
        assert len(_files(item)) == 1, item["id"]


def test_the_six_compat_files_are_all_still_covered_and_bound() -> None:
    items = _compat_items()
    assert sorted(f for i in items for f in _files(i)) == sorted(COMPAT_FILES)
    for item in items:
        if item.get("execution_scope") == "local_done_gate":
            # The dogfood run takes over 200 s, past the hosted ceiling.
            assert _files(item) == [DOGFOOD], item["id"]
        else:
            assert item.get("binds_ac") == ["AC2"], item["id"]


def test_control_a_multi_file_item_is_detected() -> None:
    multi = {"checks": [{"check_value": "pytest tests/a.py tests/b.py -q"}]}
    assert len(_files(multi)) == 2
