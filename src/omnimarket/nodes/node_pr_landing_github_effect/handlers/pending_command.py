# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read the orchestrator's own state_io row, without seeding or advancing it."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from functools import partial

import yaml
from omnibase_infra.runtime.models.model_postgres_pool_config import (
    ModelPostgresPoolConfig,
)
from omnibase_infra.runtime.providers.provider_postgres_pool import ProviderPostgresPool
from omnibase_infra.runtime.state_io.state_store_adapter import StateStoreAdapter

from omnimarket.config.settings import get_settings
from omnimarket.enums.enum_pr_landing_refusal_detail import (
    EnumPrLandingRefusalDetail,
)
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
    holds_mutation,
    match_in_flight,
    owns_mutation,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.row_store import (
    decode_row,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.write_authorization import (
    PendingAnswer,
    PendingRead,
    not_authorized,
    unreadable,
)

# The load half of StateStoreAdapter. The effect cannot write the row.
LoadLanding = Callable[[str], Awaitable[tuple[str, int] | None]]


async def load_landing_row(key: str) -> tuple[str, int] | None:
    with CONTRACT_PATH.open(encoding="utf-8") as stream:
        source = yaml.load(stream, Loader=YAML_LOADER)["state_io"]
    if source["database"] != "omnibase_infra":
        raise ValueError("Unsupported landing state store")
    # The analytics fallback of get_effective_postgres_dsn cannot own this row.
    dsn = get_settings().omnibase_infra_db_url.get_secret_value().strip()
    if not dsn:
        raise ValueError("The landing state store is not configured")
    pool = ProviderPostgresPool(ModelPostgresPoolConfig.from_dsn(dsn))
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
    load: LoadLanding = load_landing_row,
) -> PendingAnswer:
    """The first read of a queued command; the answer is false when it refuses.

    A stale refusal must not be undone by a later delivery of that request.
    """
    key = landing_key(command.repository, command.pr_number)

    async def read() -> PendingRead | None:
        stored = await load(key)
        if stored is None:
            return None
        return PendingRead(key=key, version=stored[1], row=decode_row(stored[0]))

    def refused(refusal: str) -> PendingAnswer:
        return PendingAnswer(command=command, refusal=refusal)

    detail = EnumPrLandingRefusalDetail
    try:
        first = await read()
    except Exception:
        # A store or decoding diagnostic stays local.
        return refused(unreadable(detail.READ_FAILED))
    outstanding = None if first is None else match_in_flight(first.row, command)
    if first is None or outstanding is None:
        return refused(not_authorized(detail.DISPATCH_NOT_OWNED))
    if outstanding.recovery_uncertain:
        return refused(not_authorized(detail.SEND_UNCERTAIN))
    if command.goal_binding is None:
        return refused(not_authorized(detail.BINDING_MISSING))
    if not await owns_mutation(
        first.row,
        command,
        policy_read,
        config=load_contract_config(),
        arm_gate=bind_arm_gate(),
    ):
        return refused(not_authorized())
    return PendingAnswer(
        command=command,
        first=first,
        read_again=read,
        still_owns=partial(holds_mutation, command=command, policy_read=policy_read),
    )
