# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every node contract parses with no mapping key given twice (OMN-28116).

The runtime image build admits each node through core's duplicate-refusing loader, so one contract that names a key
twice fails the build of every runtime image. ``yaml.safe_load`` keeps the last of the two and says nothing, which is
how a merge that added a block a second time passed every other test on 2026-12-22.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from omnibase_core.errors.error_duplicate_yaml_mapping_key import (
    DuplicateYamlMappingKeyError,
)
from omnibase_core.utils.util_safe_yaml_loader import load_yaml_mapping_no_duplicates

pytestmark = pytest.mark.unit

NODES = Path(__file__).resolve().parents[2] / "src/omnimarket/nodes"


def duplicate_keys(root: Path) -> list[str]:
    found: list[str] = []
    for path in sorted(root.glob("*/contract.yaml")):
        try:
            load_yaml_mapping_no_duplicates(
                path.read_text(encoding="utf-8"), source=path.parent.name
            )
        except DuplicateYamlMappingKeyError as exc:
            found.append(str(exc))
    return found


def test_no_node_contract_gives_a_key_twice() -> None:
    assert len(list(NODES.glob("*/contract.yaml"))) > 100
    assert duplicate_keys(NODES) == []


def test_a_planted_second_block_is_found(tmp_path: Path) -> None:
    node = tmp_path / "node_planted"
    node.mkdir()
    (node / "contract.yaml").write_text("name: a\nruns: 1\nruns: 1\n", encoding="utf-8")
    assert [
        ("node_planted" in line, "runs" in line) for line in duplicate_keys(tmp_path)
    ] == [(True, True)]


def test_the_host_hygiene_contract_names_caller_owed_once() -> None:
    """OMN-24610 and OMN-28213 each wrote a caller_owed block into one mapping 34 minutes apart."""
    path = NODES / "node_host_hygiene_orchestrator/contract.yaml"
    mapping = load_yaml_mapping_no_duplicates(
        path.read_text(encoding="utf-8"), source=path.parent.name
    )
    assert mapping["caller_owed"] == {"ticket": "OMN-28213", "criterion": "AC3"}
