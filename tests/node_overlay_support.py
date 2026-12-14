# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Test support: write a node deployment overlay under a temporary root (OMN-20935).

Deployment facts (hosts, endpoints) come from an overlay supplied by whoever runs the
system. A test that needs one writes it under ``tmp_path`` and points
``ONEX_SKILL_OVERLAY_ROOTS`` at that root, using only RFC 5737 documentation addresses
or ``.test`` names.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

import pytest
import yaml


def install_node_overlay(
    monkeypatch: pytest.MonkeyPatch,
    root: Path,
    node_name: str,
    fields: Mapping[str, object],
) -> Path:
    """Write ``<root>/<node_name>/overlay.yaml`` and make ``root`` the only overlay root."""
    path = root / node_name / "overlay.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(dict(fields)), encoding="utf-8")
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(root))
    return path


def isolate_from_host_overlay_store(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Hide the host's overlay store from a test (OMN-25103).

    The routing overlay resolves store-first: the overlay roots come from
    ``ONEX_SKILL_OVERLAY_ROOTS`` plus the registry root (``OMNIBASE_PATH`` or
    ``OMNI_HOME``) plus ``$HOME/.local/state/onex/overlay-store``, and a
    ``delegation_routing`` document found there beats the file a test binds
    through ``DELEGATION_ROUTING_OVERLAY_PATH``. On a lab host that document's
    ``local_endpoints`` rows then reach a test whose fixture contract does not
    declare them, and the loader refuses them as incomplete added backends.
    Pointing ``HOME`` at an empty directory and clearing the other three
    sources leaves the test only the overlay it wrote itself.
    """
    home = tmp_path / "isolated-home"
    home.mkdir(exist_ok=True)
    monkeypatch.setenv("HOME", str(home))
    for name in ("ONEX_SKILL_OVERLAY_ROOTS", "OMNIBASE_PATH", "OMNI_HOME"):
        monkeypatch.delenv(name, raising=False)


#: The integration sweep's deployment overlay as the suite supplies it.
INTEGRATION_SWEEP_OVERLAY: dict[str, str] = {
    "runtime_host": "192.0.2.10",
    "runtime_repo_path": "/srv/example/omnimarket",
    "stability_test_runtime_url": "http://192.0.2.10:18085",
    "container_health_host": "192.0.2.10",
    "infra_runtime_host": "192.0.2.10",
    "projection_api_url": "http://192.0.2.10:3002",
}


def install_lab_host_table(
    monkeypatch: pytest.MonkeyPatch,
    root: Path,
    rows: list[Mapping[str, object]],
) -> Path:
    """Write a lab host table under ``root`` and pin it through ``ONEX_LAB_RUN_HOSTS``."""
    path = root / "lab_hosts_table.yaml"
    path.write_text(yaml.safe_dump({"hosts": rows}), encoding="utf-8")
    monkeypatch.setenv("ONEX_LAB_RUN_HOSTS", str(path))
    return path


#: The lab host row the suite's runtime host (an RFC 5737 address) resolves to.
RUNTIME_HOST_ROW: dict[str, object] = {
    "name": "h-example",
    "target": INTEGRATION_SWEEP_OVERLAY["runtime_host"],
    "ssh_user": "lab-user",
}


#: The capability map's class line as the suite supplies it (the node has no packaged value).
CAPABILITY_MAP_OVERLAY: dict[str, object] = {
    "line": {"floor": 0.90, "margin": 0.07, "confidence": 0.95, "power": 0.8}
}
