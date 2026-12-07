# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Public typed interfaces for delegation evaluation.

Names load on first access: the run models take over a second to build on a slow runner, and importing one submodule
of this package must not build the others while the composed bootstrap holds the event loop (OMN-26336).
"""

from importlib import import_module
from typing import Any

_PKG = "omnimarket.nodes.node_projection_delegation_eval.models"
_MODULE_NAMES: dict[str, str] = {
    f"{_PKG}.model_delegation_eval": (
        "ModelDelegationEvalProjectionRequest "
        "ModelDelegationEvalProjectionResult "
        "ModelDelegationEvalRow"
    ),
    f"{_PKG}.model_delegation_eval_run": (
        "ModelDelegationEvalItemVerdictRow "
        "ModelDelegationEvalResultsRow "
        "ModelDelegationEvalRunProjectionRequest "
        "ModelDelegationEvalRunProjectionResult"
    ),
}
_EXPORTS: dict[str, str] = {
    name: module for module, names in _MODULE_NAMES.items() for name in names.split()
}
__all__ = sorted(_EXPORTS)


def __getattr__(name: str) -> Any:
    module = _EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(module), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted({*globals(), *_EXPORTS})
