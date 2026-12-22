# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The store reader tick reads its own overlay only under a root its unit declares (OMN-26097).

Measured 2026-12-18 on four lab hosts: the root resolver ranks the host's snapshot directory and two canonical clone paths
ahead of the roots the unit declares, so one host's tick read a hand commit's kept list in a reader clone and two read a
clone left on a November revision that kept one overlay. A reader unit reinstalled with a new declared root kept reading
the old lists, and no store-held overlay the unit's root named was ever kept.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.handlers.node_overlay_reader import (
    NodeOverlayError,
    find_declared_overlay,
    find_node_overlay,
)
from omnimarket.nodes.node_overlay_store_read_effect import (
    runtime_overlay_store_tick as tick_module,
)
from omnimarket.nodes.node_overlay_store_read_effect.runtime_overlay_store_read import (
    EXIT_UNREADABLE,
)

pytestmark = pytest.mark.unit

READER = "node_overlay_store_read_effect"
RESOLVER_CONTRACT = (
    Path(__file__).resolve().parents[4]
    / "src/omnimarket/nodes/node_overlay_roots_resolve_effect/contract.yaml"
)


def test_the_tick_loads_its_overlay_from_declared_roots_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen: list[dict[str, Any]] = []

    def record(*args: Any, **kwargs: Any) -> Any:
        seen.append(kwargs)
        raise NodeOverlayError("stop after the load")

    monkeypatch.setattr(tick_module, "load_structured_overlay", record)

    code = tick_module.main(
        ["--omni-home", str(tmp_path), "--state-dir", str(tmp_path / "run")]
    )

    assert code == EXIT_UNREADABLE
    assert seen == [{"store": None, "declared_only": True}]


def _reader_file(root: Path) -> Path:
    path = root / READER / "overlay.yaml"
    path.parent.mkdir(parents=True)
    path.write_text("{}\n", encoding="utf-8")
    return path


def _scene(tmp_path: Path) -> tuple[dict[str, str], Path, Path]:
    """A reader clone beside the registry root, at the path the resolver's contract names, and the root the unit declares."""
    relpaths = yaml.safe_load(RESOLVER_CONTRACT.read_text(encoding="utf-8"))
    clone_relpath = next(
        path
        for path in _find_key(relpaths, "canonical_clone_relpaths")
        if "reader" in path
    )
    registry = tmp_path / "lab" / "registry"
    registry.mkdir(parents=True)
    stale = _reader_file(tmp_path / "lab" / clone_relpath)
    declared = _reader_file(tmp_path / "declared")
    env = {
        "HOME": str(tmp_path / "home"),
        "OMNIBASE_PATH": str(registry),
        "ONEX_SKILL_OVERLAY_ROOTS": str(declared.parent.parent),
    }
    return env, stale, declared


def _find_key(document: Any, key: str) -> list[str]:
    if isinstance(document, dict):
        if key in document:
            return [str(item) for item in document[key]]
        for value in document.values():
            found = _find_key(value, key)
            if found:
                return found
    if isinstance(document, list):
        for value in document:
            found = _find_key(value, key)
            if found:
                return found
    return []


def test_a_reader_clone_copy_never_outranks_the_declared_root(
    tmp_path: Path,
) -> None:
    env, _stale, declared = _scene(tmp_path)

    assert find_declared_overlay(READER, env) == declared


def test_control_without_the_declared_bound_the_clone_copy_wins(
    tmp_path: Path,
) -> None:
    env, stale, _declared = _scene(tmp_path)

    assert find_node_overlay(READER, env) == stale
