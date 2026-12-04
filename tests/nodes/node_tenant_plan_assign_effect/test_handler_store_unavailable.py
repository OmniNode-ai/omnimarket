# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A store that cannot be reached, or an overlay that does not load, is a typed outcome, never a missing answer.

The node loads the deployment facts of the tenant identity database from the provision node's overlay (one database,
one overlay); the probe test writes the packaged example's synthetic shape and exercises ``main(["--probe"])`` through
the real overlay path and store construction, with no database dialed.
"""

from __future__ import annotations

import json
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from omnimarket.nodes.node_tenant_plan_assign_effect.handlers.handler_tenant_plan_assign import (
    HandlerTenantPlanAssign,
)
from omnimarket.nodes.node_tenant_plan_assign_effect.handlers.tenant_plan_postgres import (
    PlanAssignRecord,
    TenantPlanPostgres,
    TenantPlanStoreUnavailableError,
)
from omnimarket.nodes.node_tenant_plan_assign_effect.models.model_tenant_plan_assign import (
    EnumTenantPlanAssignOutcome,
    ModelTenantPlanAssignCommand,
)
from omnimarket.nodes.node_tenant_plan_assign_effect.runtime_tenant_plan_assign import (
    main,
)

pytestmark = pytest.mark.unit


class _Down(TenantPlanPostgres):
    async def assign(self, *, tenant_id: UUID, plan_code: str) -> PlanAssignRecord:
        raise TenantPlanStoreUnavailableError("OSError")


def _command() -> ModelTenantPlanAssignCommand:
    return ModelTenantPlanAssignCommand(
        command_id=uuid4(), tenant_id=uuid4(), plan_code="build"
    )


async def test_store_down_is_a_typed_failure() -> None:
    result = await HandlerTenantPlanAssign(store=_Down()).handle(_command())
    assert result.outcome == EnumTenantPlanAssignOutcome.FAILED_STORE_UNAVAILABLE
    assert "OSError" in result.detail


async def test_overlay_missing_is_a_typed_failure() -> None:
    result = await HandlerTenantPlanAssign(environ={}).handle(_command())
    assert result.outcome == EnumTenantPlanAssignOutcome.FAILED_STORE_UNAVAILABLE
    assert "overlay not loaded" in result.detail
    assert "node_tenant_provision_effect" in result.detail


def test_probe_answers_ready_through_the_provision_overlay(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The packaged example's synthetic shape under the provision overlay makes the plan probe ready."""
    overlay_dir = tmp_path / "node_tenant_provision_effect"
    overlay_dir.mkdir()
    (overlay_dir / "overlay.yaml").write_text(
        "lane: example-lane\n"
        "realms:\n"
        "  - example-realm\n"
        "database:\n"
        "  dsn_secret: tenant_identity.database.dsn\n"
        "  secret_resolver_config_path: /etc/example/secret-resolver.yaml\n"
        "  max_pool_size: 2\n"
        "  query_timeout_seconds: 10.0\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path))
    # The loader also searches the home directory and the workspace root; keep host files out of the probe.
    monkeypatch.delenv("OMNIBASE_PATH", raising=False)
    monkeypatch.delenv("OMNI_HOME", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    exit_code = main(["--probe"])
    output = capsys.readouterr()
    assert exit_code == 0, output.err
    answer = json.loads(output.out)
    assert answer["probe"] == "ready"
    assert answer["lane"] == "example-lane"
    assert answer["realms"] == ["example-realm"]
