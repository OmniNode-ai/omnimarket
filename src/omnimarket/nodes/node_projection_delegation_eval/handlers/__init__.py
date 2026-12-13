# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Public typed interfaces for delegation evaluation.

Names load on first access so that importing the writer module does not build the run models while the composed
bootstrap holds the event loop (OMN-26336).
"""

from importlib import import_module
from typing import Any

_PKG = "omnimarket.nodes.node_projection_delegation_eval.handlers"
_MODULE_NAMES: dict[str, str] = {
    f"{_PKG}.handler_delegation_eval_writer": "DelegationEvalProjectionWriter",
    f"{_PKG}.handler_projection_delegation_eval": "HandlerProjectionDelegationEval",
    f"{_PKG}.handler_projection_delegation_eval_run": "HandlerProjectionDelegationEvalRun",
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
