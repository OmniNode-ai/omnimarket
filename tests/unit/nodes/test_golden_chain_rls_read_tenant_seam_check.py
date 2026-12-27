# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Golden chain of node_rls_read_tenant_seam_check_effect (OMN-15797)."""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.nodes.node_rls_read_tenant_seam_check_effect import (
    NodeRlsReadTenantSeamCheckEffect,
)
from omnimarket.nodes.node_rls_read_tenant_seam_check_effect.models.model_rls_read_tenant_seam_check import (
    ModelRlsReadTenantSeamCheckRequest,
)

pytestmark = pytest.mark.unit


def test_request_to_result_refuses_a_statement_that_is_not_registered(
    tmp_path: Path,
) -> None:
    source = tmp_path / "src" / "omnimarket"
    (source / "migrations").mkdir(parents=True)
    (source / "migrations" / "0001.sql").write_text(
        "CREATE TABLE runs (id uuid, tenant_id uuid);\n"
    )
    (source / "store.py").write_text('LOOKUP = "SELECT id FROM runs WHERE id = $1"\n')

    result = NodeRlsReadTenantSeamCheckEffect().handle(
        ModelRlsReadTenantSeamCheckRequest(repo_root=str(tmp_path))
    )

    assert result.exit_code == 1
    assert "omnimarket | store.py | LOOKUP | SELECT | runs" in result.new
