# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26781: the MCP server node's metadata declares every import it makes."""

from __future__ import annotations

import importlib
import shutil
from pathlib import Path

from scripts.ci.check_node_metadata_dependencies import (
    check_node_dependency_scope,
    format_findings,
)

_NODE = "node_mcp_server_effect"


def test_mcp_server_metadata_declares_import_dependencies(tmp_path: Path) -> None:
    # The node directory comes from the imported package, never from this file's
    # own location: the merge-base control runs this file against the base tree,
    # where the package is absent and the import must fail.
    package = importlib.import_module(f"omnimarket.nodes.{_NODE}")
    assert package.__file__ is not None
    node_dir = Path(package.__file__).resolve().parent
    assert (node_dir / "metadata.yaml").is_file(), f"{_NODE} has no metadata.yaml"
    only_node = tmp_path / "nodes"
    shutil.copytree(
        node_dir, only_node / _NODE, ignore=shutil.ignore_patterns("__pycache__")
    )
    findings = check_node_dependency_scope(nodes_dir=only_node)
    assert findings == [], format_findings(findings)
