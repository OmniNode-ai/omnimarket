# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Shared inference wiring helpers for omnimarket nodes.

``bridge_config_loader`` builds a ``ModelInferenceBridgeConfig`` populated
from ``LLM_*_URL`` / ``LLM_*_MODEL_NAME`` env vars so reviewer nodes
(node_pr_review_orchestrator, node_hostile_reviewer_orchestrator) can resolve
caller-supplied model keys without per-node registry duplication.

``openrouter_models`` defines the free-tier OpenRouter model catalog.
``adapter_inference_bridge`` re-exports the shared bridge adapter.
"""

import importlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from omnimarket.inference.adapter_inference_bridge import (
        AdapterInferenceBridge,
        ModelInferenceAdapter,
        ModelInferenceBridgeConfig,
    )
    from omnimarket.inference.bridge_config_loader import (
        load_inference_bridge_config_from_env,
    )
    from omnimarket.inference.openrouter_models import (
        EnumModelAvailability,
        EnumOpenRouterTier,
        ModelOpenRouterModelConfig,
        get_openrouter_models,
    )
    from omnimarket.inference.protocol_config import (
        ModelInferencePromptDirective,
        ModelInferenceProtocolConfig,
        ModelInferenceProtocolProfile,
        ModelInferenceProtocolSelection,
        apply_inference_protocol,
        apply_inference_protocol_directives,
        load_inference_protocol_config,
    )
    from omnimarket.inference.task_class_authority import (
        EnumGatewayExposure,
        ModelTaskClassAuthority,
        ModelTaskClassAuthorityEntry,
        load_task_class_authority,
    )

__all__: list[str] = [
    "AdapterInferenceBridge",
    "EnumGatewayExposure",
    "EnumModelAvailability",
    "EnumOpenRouterTier",
    "ModelInferenceAdapter",
    "ModelInferenceBridgeConfig",
    "ModelInferencePromptDirective",
    "ModelInferenceProtocolConfig",
    "ModelInferenceProtocolProfile",
    "ModelInferenceProtocolSelection",
    "ModelOpenRouterModelConfig",
    "ModelTaskClassAuthority",
    "ModelTaskClassAuthorityEntry",
    "apply_inference_protocol",
    "apply_inference_protocol_directives",
    "get_openrouter_models",
    "load_inference_bridge_config_from_env",
    "load_inference_protocol_config",
    "load_task_class_authority",
]

_LAZY_EXPORTS: dict[str, str] = {
    "AdapterInferenceBridge": "omnimarket.inference.adapter_inference_bridge",
    "EnumGatewayExposure": "omnimarket.inference.task_class_authority",
    "EnumModelAvailability": "omnimarket.inference.openrouter_models",
    "EnumOpenRouterTier": "omnimarket.inference.openrouter_models",
    "ModelInferenceAdapter": "omnimarket.inference.adapter_inference_bridge",
    "ModelInferenceBridgeConfig": "omnimarket.inference.adapter_inference_bridge",
    "ModelInferencePromptDirective": "omnimarket.inference.protocol_config",
    "ModelInferenceProtocolConfig": "omnimarket.inference.protocol_config",
    "ModelInferenceProtocolProfile": "omnimarket.inference.protocol_config",
    "ModelInferenceProtocolSelection": "omnimarket.inference.protocol_config",
    "ModelOpenRouterModelConfig": "omnimarket.inference.openrouter_models",
    "ModelTaskClassAuthority": "omnimarket.inference.task_class_authority",
    "ModelTaskClassAuthorityEntry": "omnimarket.inference.task_class_authority",
    "apply_inference_protocol": "omnimarket.inference.protocol_config",
    "apply_inference_protocol_directives": "omnimarket.inference.protocol_config",
    "get_openrouter_models": "omnimarket.inference.openrouter_models",
    "load_inference_bridge_config_from_env": "omnimarket.inference.bridge_config_loader",
    "load_inference_protocol_config": "omnimarket.inference.protocol_config",
    "load_task_class_authority": "omnimarket.inference.task_class_authority",
}


def __getattr__(name: str) -> Any:
    """Load a re-exported name on first use (PEP 562).

    An eager package init built every task-class model whenever any one
    submodule was imported, which held the event loop over the composed-runtime
    boot bound.
    """
    module_path = _LAZY_EXPORTS.get(name)
    if module_path is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(importlib.import_module(module_path), name)
    globals()[name] = value
    return value
