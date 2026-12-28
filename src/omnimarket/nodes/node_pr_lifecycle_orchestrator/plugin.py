# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which class fills which slot of the pull request sweep (OMN-28672). Wiring only.

The runtime's plugin, the command line, the consumer and the merge sweep
planning run all register through here.
"""

from __future__ import annotations

from omnimarket.nodes.node_pr_lifecycle_orchestrator.container.container_inmemory import (
    bind_event_bus,
)
from omnimarket.nodes.node_pr_sweep_conclusion_compute.handlers.handler_pr_sweep_conclusion import (
    HandlerPrSweepConclusion,
)
from omnimarket.nodes.node_pr_watcher_closure_reconcile_effect.handlers.handler_pr_node_states_batched import (
    HandlerPrNodeStatesBatched,
)
from omnimarket.nodes.node_pr_watcher_closure_reconcile_effect.handlers.handler_pr_node_states_live import (
    HandlerPrNodeStatesLive,
)
from omnimarket.nodes.node_pr_watcher_closure_reconcile_effect.handlers.handler_pr_sweep_providers import (
    HandlerPrSweepProviders,
)


class PluginPrSweepProviders(HandlerPrSweepProviders):
    """The entry of the group ``onex.domain_plugins``."""

    batched_provider = HandlerPrNodeStatesBatched
    conclusion_provider = HandlerPrSweepConclusion
    live_reader = HandlerPrNodeStatesLive
    bind_bus = staticmethod(bind_event_bus)


register_pr_sweep_providers = PluginPrSweepProviders().handle
bind_run_ports = PluginPrSweepProviders().bind_run

__all__ = ["PluginPrSweepProviders", "bind_run_ports", "register_pr_sweep_providers"]
