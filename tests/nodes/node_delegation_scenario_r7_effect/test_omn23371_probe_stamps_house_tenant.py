# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-23371: a readiness leg stamps the house tenant on its run; the probe slug stays in the local mirror."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from omnimarket.handlers.delegation_readiness_probe import (
    LegTransportScope,
    ScriptedLegTransport,
    run_leg,
    seed_probe_tenant,
)
from omnimarket.nodes.node_delegation_scenario_r7_effect.handlers.handler_scenario_r7 import (
    NODE_DIR,
    load_inputs,
    load_runtime,
)
from omnimarket.projection.tenant_isolation import HOUSE_TENANT_UUID
from omnimarket.projection.tenant_registry_resolution import (
    TENANT_REGISTRY_MIRROR_TABLE,
)


def _mirror(db_path: Path) -> list[tuple[str, str]]:
    conn = sqlite3.connect(str(db_path))
    try:
        return [
            (str(r[0]), str(r[1]))
            for r in conn.execute(
                f"SELECT tenant_slug, tenant_uuid FROM {TENANT_REGISTRY_MIRROR_TABLE}"
            ).fetchall()
        ]
    finally:
        conn.close()


def test_seed_probe_tenant_mirrors_the_slug_under_the_house_uuid(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "probe.sqlite"
    seed_probe_tenant(db_path, "readiness-probe")
    assert ("readiness-probe", str(HOUSE_TENANT_UUID)) in _mirror(db_path)


def test_a_leg_run_is_stamped_with_the_house_tenant_not_the_slug(
    tmp_path: Path,
) -> None:
    runtime = load_runtime()
    inputs = load_inputs(NODE_DIR / runtime.inputs_relpath)
    spec = inputs.leg_spec()
    with LegTransportScope(ScriptedLegTransport()) as transport:
        run_leg(
            spec, transport, work_dir=tmp_path, tenant_slug=runtime.probe_tenant_slug
        )
    conn = sqlite3.connect(str(tmp_path / f"{spec.name}.sqlite"))
    try:
        tenants = {
            str(r[0])
            for r in conn.execute("SELECT tenant_id FROM delegation_events").fetchall()
        }
    finally:
        conn.close()
    assert tenants
    assert tenants == {str(HOUSE_TENANT_UUID)}


def test_a_probe_slug_the_mirror_cannot_resolve_is_refused_before_sending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.handlers import delegation_readiness_probe as probe

    monkeypatch.setattr(probe, "seed_probe_tenant", lambda *_a, **_k: None)
    runtime = load_runtime()
    inputs = load_inputs(NODE_DIR / runtime.inputs_relpath)
    with (
        LegTransportScope(ScriptedLegTransport()) as transport,
        pytest.raises(Exception, match="OMN-22221"),
    ):
        probe.run_leg(
            inputs.leg_spec(),
            transport,
            work_dir=tmp_path,
            tenant_slug=runtime.probe_tenant_slug,
        )
