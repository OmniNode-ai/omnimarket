# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Each test in this node runs against an install that has its own tenant identity.

The recorder writes the install's tenant on every row and refuses an install with none.
tests/conftest.py gives the whole repo run an initialised install, but these tests must
also pass when run alone (a reviewer's isolated snapshot, ``--confcutdir``), so the node
holds its own: a tmp store with an identity minted in it, and both default store paths
pointed there so nothing is written to a developer's real store.
"""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path

import pytest

from omnimarket.local_deployment import tenant_identity
from omnimarket.nodes.node_delegate_skill_orchestrator.ports import (
    evidence_db_resolution,
)


@pytest.fixture(autouse=True)
def _local_install_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Generator[Path, None, None]:
    store = tmp_path / "local-install" / "delegation.sqlite"
    store.parent.mkdir()
    monkeypatch.setattr(tenant_identity, "default_evidence_db_path", lambda: store)
    monkeypatch.setattr(
        evidence_db_resolution, "default_evidence_db_path", lambda: store
    )
    tenant_identity.reset_local_tenant_identity_cache()
    tenant_identity.mint_local_tenant_identity(db_path=store)
    tenant_identity.reset_local_tenant_identity_cache()
    yield store
    tenant_identity.reset_local_tenant_identity_cache()
