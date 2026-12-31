# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Both writers may read the price table in every topology file (OMN-26688 AC20).

At its start a writer compares the tables of its contract with the rights in the files of
its own omnibase_infra, and does not start when one is missing. The delegation writer asks
the resolver of the runtime, the savings writer the one for a program that runs alone.

Failure modes, listed before the tests:
  C7  a contract does not declare the read, or asks for more than a read
  C7  a topology file does not give the right, and a writer of the cloud does not start
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from omnibase_core.models.contracts.subcontracts.model_db_table_declaration import (
    ModelDbTableDeclaration,
)
from omnibase_core.models.core.model_deployment_topology import ModelDeploymentTopology
from omnibase_infra.runtime.auto_wiring.handler_wiring import (
    _resolve_projection_database_target,
)
from omnibase_infra.runtime.auto_wiring.standalone_projection_bindings import (
    resolve_standalone_projection_bindings,
)
from omnibase_infra.topology import load_topology_profile
from omnibase_infra.topology.application_database import SUPPORTED_TOPOLOGY_PROFILES
from pydantic import SecretStr

pytestmark = pytest.mark.unit

_TABLE = "provider_price_lists"
_NODES = Path(__file__).resolve().parents[3] / "src/omnimarket/nodes"


class _SecretStore:
    """Stands in for the secret store of the cloud."""

    def get_secret(self, _ref: str, *, required: bool = True) -> SecretStr:
        return SecretStr("postgresql://a-made-up-address/db")


def _tables(node: str) -> list[ModelDbTableDeclaration]:
    contract = yaml.safe_load((_NODES / node / "contract.yaml").read_text("utf-8"))
    return [
        ModelDbTableDeclaration.model_validate(raw)
        for raw in contract["db_io"]["db_tables"]
    ]


def _runtime(topology: ModelDeploymentTopology) -> tuple[str, bool]:
    """The delegation writer: who reads the table, and whether it may also write."""
    target = _resolve_projection_database_target(
        _tables("node_projection_delegation"), topology
    )
    (table,) = [one for one in target.table_targets if one.table.name == _TABLE]
    assert table.read_binding is not None
    return table.read_binding.principal, table.write_binding is not None


def _alone(topology: ModelDeploymentTopology) -> tuple[str, bool]:
    """The savings writer. The environment and the secret store name the databases."""
    bindings = resolve_standalone_projection_bindings(
        _tables("node_projection_savings"),
        topology,
        secret_resolver=_SecretStore(),
    )
    reader = bindings.bindings[bindings.read_binding_for(_TABLE)]
    try:
        bindings.write_binding_for(_TABLE)
    except ValueError:
        return reader.principal, False
    return reader.principal, True


@pytest.fixture(autouse=True)
def _addresses(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("ONEX_TENANT_DB_URL", "OMNINODE_INTERNAL_DB_URL"):
        monkeypatch.setenv(name, "postgresql://a-made-up-address/db")


def _without_the_right(topology: ModelDeploymentTopology) -> ModelDeploymentTopology:
    """The same file, but no account has a right to the price table."""
    raw: dict[str, Any] = topology.model_dump(mode="json")
    left_out = 0
    for database in raw["databases"].values():
        for principal in database["principals"].values():
            for grant in principal["grants"]:
                if _TABLE in (grant.get("objects") or ()):
                    grant["objects"] = [
                        one for one in grant["objects"] if one != _TABLE
                    ]
                    left_out += 1
    assert left_out
    return ModelDeploymentTopology.model_validate(raw)


@pytest.mark.parametrize("writer", [_runtime, _alone], ids=["delegation", "savings"])
@pytest.mark.parametrize("profile", sorted(SUPPORTED_TOPOLOGY_PROFILES))
def test_a_writer_reads_the_prices_and_does_not_start_without_the_right(
    profile: str, writer: Callable[[ModelDeploymentTopology], tuple[str, bool]]
) -> None:
    topology = load_topology_profile(profile)
    assert writer(topology) == ("omninode_runtime", False)
    with pytest.raises(ValueError, match=_TABLE):
        writer(_without_the_right(topology))
