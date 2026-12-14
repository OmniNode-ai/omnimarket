# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""POST /v1/auth/provision is a contract-declared mount with the narrowest prefix, and its SQL keys the tenant by sub."""

from __future__ import annotations

from pathlib import Path

import pytest
from omnibase_infra.models.model_http_mount import ModelHttpMount

from omnimarket.nodes.node_auth_provision_effect.handlers import auth_provision_postgres
from tests.nodes.tenant_read_support import contract_of

pytestmark = pytest.mark.unit
NODE = "node_auth_provision_effect"
ROOT = Path(__file__).resolve().parents[3] / "src/omnimarket/nodes" / NODE


def test_the_route_has_its_own_contract_mount_equal_to_its_path() -> None:
    contract = contract_of(NODE)
    mount = ModelHttpMount.from_contract_block(contract["http_mount"])
    assert mount is not None
    assert mount.path_prefix == "/v1/auth/provision" == contract["http_route"]["path"]
    assert contract["http_route"]["methods"] == ["POST"]
    assert mount.factory.startswith(f"omnimarket.nodes.{NODE}.handlers.http_app:")


def test_the_node_reads_no_environment() -> None:
    for source in ROOT.rglob("*.py"):
        text = source.read_text()
        assert "os.environ" not in text, source
        assert "getenv" not in text, source


def test_the_insert_is_idempotent_on_the_signup_sub() -> None:
    sql = auth_provision_postgres._INSERT
    assert (
        "ON CONFLICT (created_by_sub) WHERE created_by_sub IS NOT NULL DO NOTHING"
        in sql
    )
    assert "'NEEDS_KC_PATCH'" in sql
    assert "created_by_sub = $1" in auth_provision_postgres._BY_SUB
