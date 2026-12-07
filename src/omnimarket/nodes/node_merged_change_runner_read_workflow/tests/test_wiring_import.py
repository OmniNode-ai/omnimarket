"""Wiring-evidence import for check_unimported_handlers.py.

Not collected by CI (node-local src/ tests) and deliberately not a second test suite. This file exists solely so a
real ``import`` of ``HandlerRunnerReadReadyEdgeRoute`` appears under ``src/omnimarket`` outside its own defining file,
the wiring-evidence shape ``check_unimported_handlers.py`` requires (mirrors
``node_projection_tenant_registry/tests/test_wiring_import.py``).
"""

from __future__ import annotations

from omnimarket.nodes.node_merged_change_runner_read_workflow.handlers.handler_runner_read_ready_edge import (
    HandlerRunnerReadReadyEdgeRoute,
)


def test_handler_class_importable() -> None:
    assert HandlerRunnerReadReadyEdgeRoute.__name__ == "HandlerRunnerReadReadyEdgeRoute"
