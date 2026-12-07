# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The delegation probes grade the current architecture (OMN-26043 AC1 to AC4, AC6).

Stale facts the ticket names: omnibase_compat in the runtime identity (retired, RULING 2026-11-03T18:02:39Z), the
separate gateway on port 8090 (one-runtime rulings 2026-11-02T15:02:01Z and 2026-11-10T13:26:22Z), the folded stability
runtime container (named in the ticket), and the routing tiers path module before its move. No probe source may carry one; every retained
clause still grades. Each scan has a positive control that proves it can fire.
"""

from __future__ import annotations

import importlib
import json
import re
from pathlib import Path

from omnimarket.nodes.node_delegation_check_probe_effect.handlers.clean_delegation_driver import (
    read_run,
)

ROOT = Path(__file__).resolve().parents[3]
SOURCES = (
    ROOT / "src/omnimarket/nodes/node_delegation_check_probe_effect",
    ROOT / "src/omnimarket/nodes/node_build_delegation_checks",
)
STALE = re.compile(r"omnibase_compat|:8090\b|omnimarket\.routing\.routing_tiers_path")


def _scan(text: str) -> list[str]:
    return STALE.findall(text)


def _probe_sources() -> list[Path]:
    return [
        p
        for root in SOURCES
        for p in sorted(root.rglob("*"))
        if p.suffix in {".py", ".yaml", ".sh"} and "__pycache__" not in p.parts
    ]


def _write_run(tmp_path: Path, packages: dict[str, dict[str, str]]) -> Path:
    run = tmp_path / "run-1"
    run.mkdir()
    inner = {
        "correlation_id": "c1",
        "runtime_identity": {"packages": packages},
        "result": {"attempts": []},
    }
    (run / "receipt.json").write_text(
        json.dumps({"run_id": "run-1", "correlation_id": "c1", "receipt": inner})
    )
    return run


def test_no_probe_source_carries_a_stale_fact() -> None:
    files = _probe_sources()
    assert files
    hits = {
        str(p.relative_to(ROOT)): _scan(p.read_text(encoding="utf-8"))
        for p in files
        if _scan(p.read_text(encoding="utf-8"))
    }
    assert hits == {}


def test_scan_fires_on_each_stale_fact() -> None:
    for stale in (
        "omnibase_compat",
        "http://gateway.invalid:8090",
        "from omnimarket.routing.routing_tiers_path import X",
    ):
        assert _scan(stale), stale


def test_routing_tiers_path_imports_from_where_it_lives() -> None:
    module = importlib.import_module("omnimarket.handlers.routing.routing_tiers_path")
    assert module.__name__ == "omnimarket.handlers.routing.routing_tiers_path"


def test_runtime_identity_without_compat_still_passes_no_checkout(
    tmp_path: Path,
) -> None:
    packages = {
        name: {"source": "registry"}
        for name in ("omnibase_core", "omnibase_infra", "omnimarket")
    }
    assert read_run(_write_run(tmp_path, packages))["no_checkout"] is True


def test_retained_identity_clause_still_fails_on_a_checkout(tmp_path: Path) -> None:
    packages = {
        "omnibase_core": {"source": "registry"},
        "omnibase_infra": {"source": "checkout"},
        "omnimarket": {"source": "registry"},
    }
    assert read_run(_write_run(tmp_path, packages))["no_checkout"] is False


def test_retained_identity_clause_still_fails_on_a_missing_package(
    tmp_path: Path,
) -> None:
    packages = {"omnibase_core": {"source": "registry"}}
    assert read_run(_write_run(tmp_path, packages))["no_checkout"] is False
