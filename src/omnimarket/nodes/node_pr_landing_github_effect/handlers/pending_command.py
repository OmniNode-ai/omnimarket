# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read the orchestrator's own state_io row, without seeding or advancing it."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

import yaml
from omnibase_infra.runtime.models.model_postgres_pool_config import (
    ModelPostgresPoolConfig,
)
from omnibase_infra.runtime.providers.provider_postgres_pool import ProviderPostgresPool
from omnibase_infra.runtime.state_io.state_store_adapter import StateStoreAdapter

from omnimarket.config.settings import get_settings
from omnimarket.events.pr_landing.model_pr_landing_observation import (
    landing_key,
)
from omnimarket.events.pr_landing_github.model_github_pr_state_fact import (
    ModelGithubPrStateFact,
)
from omnimarket.events.pr_landing_github.model_pr_landing_github_request import (
    ModelPrLandingGithubRequest,
)
from omnimarket.handlers.libyaml_loader import YAML_LOADER
from omnimarket.nodes.node_pr_landing_orchestrator.container.container_inmemory import (
    bind_arm_gate,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.contract_config import (
    CONTRACT_PATH,
    load_contract_config,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.core import (
    owns_mutation,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.row_store import (
    decode_row,
)

# The load half of StateStoreAdapter. The effect cannot write the row.
LoadLanding = Callable[[str], Awaitable[tuple[str, int] | None]]


async def _load(key: str) -> tuple[str, int] | None:
    with CONTRACT_PATH.open(encoding="utf-8") as stream:
        source = yaml.load(stream, Loader=YAML_LOADER)["state_io"]
    if source["database"] != "omnibase_infra":
        raise ValueError("Unsupported landing state store")
    # The analytics fallback of get_effective_postgres_dsn cannot own this row.
    dsn = get_settings().omnibase_infra_db_url.get_secret_value().strip()
    if not dsn:
        raise ValueError("The landing state store is not configured")
    pool = ProviderPostgresPool(
        ModelPostgresPoolConfig.from_dsn(dsn, min_size=1, max_size=1)
    )
    adapter = StateStoreAdapter(
        dsn,
        table=source["table"],
        key_column=source["key"],
        pool_factory=pool.create,
    )
    try:
        return await adapter.load(key)
    finally:
        await adapter.close()


async def is_command_pending(
    command: ModelPrLandingGithubRequest,
    policy_read: ModelGithubPrStateFact,
    *,
    load: LoadLanding = _load,
) -> bool:
    """A stale refusal must not be undone by a later delivery of that request."""
    stored = await load(landing_key(command.repository, command.pr_number))
    return stored is not None and await owns_mutation(
        decode_row(stored[0]),
        command,
        policy_read,
        config=load_contract_config(),
        arm_gate=bind_arm_gate(),
    )
