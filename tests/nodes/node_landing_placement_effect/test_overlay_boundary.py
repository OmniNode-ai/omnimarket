# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Deployment inputs and node discovery are executable contracts."""

from __future__ import annotations

import importlib.metadata
import json

import pytest
import yaml
from pydantic import ValidationError

from omnimarket.handlers.node_overlay_reader import NodeOverlayError
from omnimarket.nodes.node_landing_placement_effect import (
    ModelLandingPlacementRequest,
    NodeLandingPlacementEffect,
    overlay,
)
from omnimarket.nodes.node_landing_placement_effect.handlers import (
    handler_landing_placement as handler,
)

pytestmark = pytest.mark.unit


def test_overlay_host_rows_and_pinned_table_precedence(tmp_path):
    (host,) = [h for h in handler.load_pool() if not h.local]
    assert host.name == "n14"
    pinned = tmp_path / "table.yaml"
    pinned.write_text(
        yaml.safe_dump(
            {
                "hosts": [
                    {
                        "name": "host-other",
                        "target": "192.0.2.8",
                        "cap": 3,
                        "codex": True,
                        "parity_clones": ["repo-fixture"],
                    },
                ]
            }
        )
    )
    hosts = handler.load_pool({"ONEX_LAB_RUN_HOSTS": str(pinned)})
    assert hosts[1].name == "host-other"
    assert hosts[1].cap == 3
    assert hosts[1].parity_clones == ("repo-fixture",)
    explicit = {
        "LANDING_POOL_HOSTS": json.dumps([{"name": "explicit", "local": True}]),
        "ONEX_LAB_RUN_HOSTS": str(pinned),
    }
    assert [h.name for h in handler.load_pool(explicit)] == ["explicit"]


def test_node_result_and_request_are_frozen():
    node = NodeLandingPlacementEffect()
    request = ModelLandingPlacementRequest(probe=False)
    result = node.handle(request)
    assert len(result.hosts) == 2
    assert result.source == "lab_hosts.hosts overlay"
    assert result.readings == ()
    with pytest.raises(ValidationError):
        request.probe = True
    with pytest.raises(ValidationError):
        result.source = "changed"
    with pytest.raises(ValidationError):
        result.hosts[0].name = "changed"


def test_entry_point_and_contract_are_discoverable():
    entries = importlib.metadata.entry_points(group="onex.nodes")
    entry = next(e for e in entries if e.name == "node_landing_placement_effect")
    assert entry.load().NodeLandingPlacementEffect is NodeLandingPlacementEffect
    contract = yaml.safe_load(NodeLandingPlacementEffect.contract_path.read_text())
    assert contract["handler"]["class"] == "HandlerLandingPlacement"
    assert contract["input_model"]["name"] == "ModelLandingPlacementRequest"
    assert contract["output_model"]["name"] == "ModelLandingPlacementResult"


@pytest.mark.parametrize(
    ("reader", "key"),
    [
        (handler.load_pool, "lab_hosts.hosts"),
        (overlay.plugin_source, "repos.plugin_source"),
        (overlay.beside_root_clones, "repos.beside_root"),
        (overlay.registry_roots_sh, "lab_hosts.registry_root_candidates"),
        (lambda: handler.host_path_env("/fixture-registry"), "repos.private_data"),
        (lambda: handler.hygiene_vocab_lines(), "repos.private_data_home_envs"),
    ],
)
def test_missing_overlay_values_refuse_by_key(tmp_path, monkeypatch, reader, key):
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path / "empty"))
    with pytest.raises(NodeOverlayError, match=key.replace(".", r"\.")):
        reader()


@pytest.mark.parametrize(
    "missing",
    [
        "vocabulary_rel",
        "lab_vocabulary_rel",
    ],
)
def test_missing_vocabulary_field_names_the_key(monkeypatch, missing):
    import os
    from pathlib import Path

    root = Path(os.environ["ONEX_SKILL_OVERLAY_ROOTS"])
    path = root / "hygiene_vocab" / "overlay.yaml"
    document = yaml.safe_load(path.read_text())
    del document[missing]
    path.write_text(yaml.safe_dump(document))
    with pytest.raises(NodeOverlayError, match=rf"hygiene_vocab\.{missing}"):
        handler.hygiene_vocab_lines()


def test_registry_root_override_and_shell_words(monkeypatch):
    monkeypatch.setenv("ONEX_REGISTRY_ROOT", "/fixture-registry")
    assert overlay.registry_roots_sh() == '"/fixture-registry"'
    assert (
        handler.host_path_env("/fixture-registry")["ONEX_WORKSPACE_CONFIG_ROOT"]
        == "/fixture-registry/../repo-private-data"
    )


def test_disabled_pool_does_not_resolve_any_probe_configuration(tmp_path, monkeypatch):
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path / "empty"))
    assert handler.read_pool([]) == []


def test_ledger_adapter_resolves_the_existing_tool_by_overlay_role(monkeypatch):
    import subprocess
    import sys

    seen = []
    monkeypatch.delenv("ONEX_LEDGER_PATH", raising=False)
    monkeypatch.setenv("ONEX_REGISTRY_ROOT", "/fixture-registry")

    def run(argv, **kwargs):
        seen.append(argv)
        return subprocess.CompletedProcess(argv, 0, "accepted", "")

    monkeypatch.setattr(subprocess, "run", run)
    assert handler.ledger_append_row("fixture row") == (True, "accepted")
    assert seen[0] == [
        sys.executable,
        "/fixture-registry/repo-plugin-source/plugins/omni/scripts/onex_ledger.py",
        "/fixture-registry/docs/tracking/ROLLING_WORK_LEDGER.md",
        "--append",
        "fixture row",
    ]


def test_golden_chain_has_runtime_type_hints_and_local_dispatch():
    from typing import get_type_hints

    from omnimarket.nodes.node_landing_placement_effect import (
        ModelLandingPlacementResult,
    )
    from omnimarket.nodes.node_landing_placement_effect.handlers import (
        HandlerLandingPlacement,
    )

    hints = get_type_hints(HandlerLandingPlacement.handle)
    assert hints["request"] is ModelLandingPlacementRequest
    assert hints["return"] is ModelLandingPlacementResult
    contract = yaml.safe_load(NodeLandingPlacementEffect.contract_path.read_text())
    assert contract["handler_routing"]["default_handler"] == (
        contract["handler"]["module"] + ":" + contract["handler"]["class"]
    )
    assert contract["event_bus"] == {"subscribe_topics": [], "publish_topics": []}


def test_moved_suite_retains_every_test_and_assertion_predicate():
    import ast
    from pathlib import Path

    root = Path(__file__).parent

    def inventory(path):
        tree = ast.parse(path.read_text())
        result = {}
        for node in tree.body:
            if isinstance(node, ast.FunctionDef):
                assertions = [n for n in ast.walk(node) if isinstance(n, ast.Assert)]

                def predicates(expr):
                    if isinstance(expr, ast.BoolOp) and isinstance(expr.op, ast.And):
                        return sum(predicates(v) for v in expr.values)
                    return 1

                result[node.name] = sum(predicates(n.test) for n in assertions)
        return result

    for baseline in (root / "source_test_fixtures").glob("*.py.txt"):
        assert inventory(baseline) == inventory(
            root / baseline.name.removesuffix(".txt")
        )


def test_moved_files_have_no_retired_registry_variable():
    from pathlib import Path

    node = NodeLandingPlacementEffect.contract_path.parent
    moved = [
        *node.rglob("*.py"),
        *Path(__file__).parent.rglob("*.py"),
        *Path(__file__).parent.rglob("*.txt"),
    ]
    assert moved
    retired = "OMNI" + "_HOME"
    assert all(retired not in path.read_text() for path in moved)
