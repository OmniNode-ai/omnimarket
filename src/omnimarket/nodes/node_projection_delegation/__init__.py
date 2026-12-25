from omnimarket.nodes.node_projection_delegation.handlers.handler_delegation import (
    DelegationProjectionRunner,
)

__all__ = [
    "DelegationProjectionRunner",
    "HandlerCloudRunPrompt",
    "NodeProjectionDelegation",
]
from omnimarket.nodes.node_projection_delegation.handlers.handler_projection_delegation import (
    HandlerProjectionDelegation,
)
from omnimarket.nodes.node_projection_delegation.handlers.handler_runtime_writer import (
    HandlerCloudRunPrompt,
)


class NodeProjectionDelegation(HandlerProjectionDelegation):
    """ONEX entry-point wrapper for HandlerProjectionDelegation."""
