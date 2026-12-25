# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-24939: node source does not resolve a ``.onex_state`` path against the working directory.

A relative ``.onex_state/...`` value resolves against the process working directory, which in the runtime container is a
read-only root: every dispatch then fails with ``PermissionError`` on ``/app/.onex_state``. Node code resolves state
paths through ``omnimarket.config.state_root`` (``resolve_state_path`` / ``resolve_onex_state_root``).

This ratchet fails on a ``Path(...)`` built in node source from

* a string literal that starts with ``.onex_state``, or
* an overlay value named ``state_path`` or ``post_policy_state_path`` (an attribute read), which the overlay writes
  as a relative ``.onex_state/...`` path,

unless the enclosing function also calls the helper. The ``_PRE_EXISTING`` pins below are the literal sites that
existed when the ratchet landed; the test fails when a pin no longer matches a site, so the list only shrinks.
"""

from __future__ import annotations

import ast
from functools import cache
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_NODES = Path(__file__).resolve().parents[1] / "src/omnimarket/nodes"
_HELPERS = frozenset(
    {"resolve_state_path", "resolve_state_path_under", "resolve_onex_state_root"}
)
_OVERLAY_STATE_ATTRS = frozenset({"state_path", "post_policy_state_path"})

# (path under src/omnimarket/nodes, literal) -> number of sites at landing. Shrink only; never add.
_PRE_EXISTING: dict[tuple[str, str], int] = {
    (
        "node_env_sync_alert_effect/handlers/handler_env_sync_alert_effect.py",
        ".onex_state",
    ): 1,
    ("node_overnight/handlers/overseer_tick.py", ".onex_state/overseer-active.flag"): 1,
    ("node_overnight/handlers/overseer_tick.py", ".onex_state/overseer-ticks.jsonl"): 1,
    ("node_pipeline_cache_effect/handlers/handler_pipeline_cache.py", ".onex_state"): 1,
    (
        "node_swarm_supervisor_orchestrator/handlers/handler_swarm_supervisor_orchestrator.py",
        ".onex_state",
    ): 1,
    ("node_worker_stall_recovery/handlers/handler_stall_recovery.py", ".onex_state"): 2,
    (
        "node_github_schedule_observer_effect/handlers/handler_github_schedule_observer.py",
        "overlay state_path",
    ): 1,
    ("node_lab_alarm/adapters/routed_delivery_adapters.py", "overlay state_path"): 1,
    ("node_lab_alarm/runtime_lab_alarm.py", "overlay state_path"): 2,
    (
        "node_merge_sweep_effect/handlers/handler_merge_sweep_load_facts.py",
        "overlay state_path",
    ): 1,
    (
        "node_pr_watcher_closure_reconcile_effect/handlers/handler_pr_watcher_closure_reconcile.py",
        "overlay state_path",
    ): 1,
}


def _calls_helper(scope: ast.AST) -> bool:
    for node in ast.walk(scope):
        if isinstance(node, ast.Call):
            fn = node.func
            name = fn.id if isinstance(fn, ast.Name) else getattr(fn, "attr", "")
            if name in _HELPERS:
                return True
    return False


def offending_sites(source: str) -> list[tuple[int, str]]:
    """(line, what) of each ``Path(...)`` built from a state literal or overlay state value without the helper."""
    tree = ast.parse(source)
    found: list[tuple[int, str]] = []

    def visit(node: ast.AST, scope_has_helper: bool) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            scope_has_helper = _calls_helper(node)
        if isinstance(node, ast.Call) and node.args:
            fn = node.func
            name = fn.id if isinstance(fn, ast.Name) else getattr(fn, "attr", "")
            first = node.args[0]
            if name in {"Path", "PurePath"}:
                if (
                    isinstance(first, ast.Constant)
                    and isinstance(first.value, str)
                    and first.value.startswith(".onex_state")
                ):
                    found.append((node.lineno, first.value))
                elif (
                    isinstance(first, ast.Attribute)
                    and first.attr in _OVERLAY_STATE_ATTRS
                    and not scope_has_helper
                ):
                    found.append((node.lineno, f"overlay {first.attr}"))
        for child in ast.iter_child_nodes(node):
            visit(child, scope_has_helper)

    visit(tree, False)
    return found


@cache
def _scan() -> dict[tuple[str, str], int]:
    counts: dict[tuple[str, str], int] = {}
    for path in sorted(_NODES.rglob("*.py")):
        rel = path.relative_to(_NODES).as_posix()
        if "/tests/" in f"/{rel}":
            continue
        for _line, what in offending_sites(path.read_text(encoding="utf-8")):
            counts[(rel, what)] = counts.get((rel, what), 0) + 1
    return counts


def test_no_new_state_path_resolved_against_the_working_directory() -> None:
    found = _scan()
    new = {k: v for k, v in found.items() if v > _PRE_EXISTING.get(k, 0)}
    assert not new, (
        "a Path built from a .onex_state literal or an overlay state path, with no resolve_state_path from "
        f"omnimarket.handlers.state_path: {new}"
    )


def test_pre_existing_pins_only_shrink() -> None:
    found = _scan()
    stale = {k: v for k, v in _PRE_EXISTING.items() if found.get(k, 0) < v}
    assert not stale, f"remove or lower these pins, the sites are gone: {stale}"


def test_ratchet_flags_a_literal_and_an_overlay_value() -> None:
    assert offending_sites(
        'from pathlib import Path\nP = Path(".onex_state/x/y.json")\n'
    )
    assert offending_sites("def f(o):\n    return Path(o.state_path)\n")
    assert offending_sites("def f(o):\n    return Path(o.post_policy_state_path)\n")


def test_ratchet_passes_the_helper_and_unrelated_paths() -> None:
    helped = (
        "def f(o):\n"
        "    p = resolve_state_path(o.state_path, purpose='x')\n"
        "    return Path(o.state_path), p\n"
    )
    assert offending_sites(helped) == []
    assert offending_sites('Path("/abs/.onex_state")\nPath(some_var)\n') == []
