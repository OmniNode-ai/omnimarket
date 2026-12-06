"""OMN-26471's AC7 integration proof runs the node through the canonical wrapper.

`uv run --frozen onex node ...` inside the dod-verify venv resolves `onex` to
that venv's own entry, which the dispatch guard refuses ("omnimarket is NOT
INSTALLED from git"), so the local Done gate read the item as failed. The
canonical wrapper under omnibase_infra/scripts runs the same node and passes.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

_CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-26471.yaml"
_ITEM = "dod-omn26471-ac7-integration-proof"


def _node_command() -> str:
    document = yaml.safe_load(_CONTRACT.read_text(encoding="utf-8"))
    for entry in document["dod_evidence"]:
        if entry["id"] == _ITEM:
            for check in entry["checks"]:
                if "node_cross_owner_ask_check_compute" in str(check["check_value"]):
                    return " ".join(str(check["check_value"]).split())
    raise AssertionError(f"{_ITEM} has no node command")


def test_node_command_does_not_resolve_onex_through_uv_run() -> None:
    assert "uv run" not in _node_command()


def test_node_command_uses_the_canonical_wrapper_with_omnibase_path() -> None:
    command = _node_command()
    assert (
        "omnibase_infra/scripts/onex node node_cross_owner_ask_check_compute" in command
    )
    assert '--omnibase-path "${OMNI_HOME:?}"' in command
