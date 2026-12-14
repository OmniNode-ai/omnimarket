# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""GET /v1/whoami is a contract-declared mount with the narrowest prefix and reads no environment."""

from __future__ import annotations

from pathlib import Path

import pytest
from omnibase_infra.models.model_http_mount import ModelHttpMount

from tests.nodes.tenant_read_support import contract_of

pytestmark = pytest.mark.unit
NODE = "node_whoami_read_effect"


def test_the_route_has_its_own_contract_mount_equal_to_its_path() -> None:
    contract = contract_of(NODE)
    mount = ModelHttpMount.from_contract_block(contract["http_mount"])
    assert mount is not None
    assert mount.path_prefix == "/v1/whoami" == contract["http_route"]["path"]
    assert contract["http_route"]["methods"] == ["GET"]
    assert mount.factory.startswith(f"omnimarket.nodes.{NODE}.handlers.http_app:")


def test_the_node_reads_no_environment() -> None:
    root = Path(__file__).resolve().parents[3] / "src/omnimarket/nodes" / NODE
    for source in root.rglob("*.py"):
        text = source.read_text()
        assert "os.environ" not in text, source
        assert "getenv" not in text, source
