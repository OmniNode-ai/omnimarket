# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Runtime dispatch entrypoint for the tenant registry projection."""

from omnibase_infra.runtime.auto_wiring.context import ModelAutoWiringContext
from omnibase_infra.runtime.auto_wiring.models import ModelLifecycleHookResult

from omnimarket.handlers.handler_projection_runtime_writer import (
    RuntimeProjectionWriter,
)
from omnimarket.nodes.node_projection_tenant_registry.handlers.handler_tenant_registry_projection import (
    HandlerTenantRegistryProjectionRunner,
)


class TenantMirrorProjectionWriter(RuntimeProjectionWriter):
    """Apply the existing writer once for each runtime delivery."""

    runner_type = HandlerTenantRegistryProjectionRunner


async def fill_mirror_on_start(
    context: ModelAutoWiringContext,
) -> ModelLifecycleHookResult:
    """Contract ``on_start`` hook: fill the mirror from the topic before consuming."""
    _, refused = await HandlerTenantRegistryProjectionRunner().fill_mirror_from_topic()
    if refused:
        return ModelLifecycleHookResult.failed(context.phase, "; ".join(refused))
    return ModelLifecycleHookResult.succeeded(context.phase)
