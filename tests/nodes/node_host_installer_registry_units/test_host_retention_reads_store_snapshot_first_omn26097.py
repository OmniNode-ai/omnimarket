# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The host retention units read the host's snapshot of the settings store before the bootstrap root (OMN-26097).

Measured 2026-12-18 on four lab hosts: the store held node_host_retention_effect at revision 3 (new uv cache
paths, one host's twelve runner roots), every retention unit named the bootstrap root as its only overlay root, and the clone
holds the overlay's bootstrap default, so every pass read the default and the store revision changed nothing. Appending the
snapshot directory, as the other store-reading units do, does not help here: the clone answers first. The retention units
put the snapshot directory first, so the store's copy wins and the clone answers only for an overlay the store reader keeps
no copy of.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    HandlerRegistryUnits,
    load_units,
)
from tests.nodes.node_host_installer_registry_units.test_registry_units import (
    Recorder,
    make_checkout,
    request,
)

pytestmark = pytest.mark.unit

LINUX_PYTHON = "/usr/bin/python3.12"
HANDLER = "omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units"
UNITS = ("host-retention-uv-cache-systemd", "host-retention-uv-cache-launchd")
SNAPSHOT_TAIL = ".local/state/onex/overlay-store"
SNAPSHOT_ROOT = "{home}/" + SNAPSHOT_TAIL
VARIABLE = "ONEX_SKILL_OVERLAY_ROOTS"


@pytest.fixture(autouse=True)
def linux_python(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        f"{HANDLER}.interpreter_present", lambda path: path == LINUX_PYTHON
    )
    monkeypatch.setattr(
        shutil, "which", lambda name: "/usr/bin/uv" if name == "uv" else None
    )


@pytest.mark.parametrize("name", UNITS)
def test_each_retention_unit_prepends_the_store_snapshot_root(name: str) -> None:
    unit = load_units()[name]
    assert unit["environment_prepend_roots"] == {VARIABLE: [SNAPSHOT_ROOT]}
    assert "environment_append_roots" not in unit


def _roots(tmp_path: Path, path_overrides: dict[str, str]) -> list[str]:
    unit = load_units()["host-retention-uv-cache-systemd"]
    branch = tmp_path / "branch"
    revision = make_checkout(branch, entry=unit["entry_file"])
    result = HandlerRegistryUnits(Recorder()).handle(
        request(
            tmp_path,
            unit="host-retention-uv-cache-systemd",
            mode="dry-run",
            project_path=str(branch),
            expected_revision=revision,
            path_overrides=path_overrides,
        )
    )
    assert result.status == "success", result.stderr
    line = next(line for line in result.rendered.splitlines() if f"{VARIABLE}=" in line)
    return line.split(f"{VARIABLE}=")[1].split('"')[0].split(":")


def test_the_rendered_unit_reads_the_snapshot_before_the_bootstrap_root(
    tmp_path: Path,
) -> None:
    roots = _roots(tmp_path, {})
    assert roots[0] == str(tmp_path / "home" / SNAPSHOT_TAIL)
    assert len(roots) == 2
    assert SNAPSHOT_TAIL not in roots[1]


def test_an_override_names_the_whole_value_and_takes_no_prepended_root(
    tmp_path: Path,
) -> None:
    declared = str(tmp_path / "declared-root")
    assert _roots(tmp_path, {VARIABLE: declared}) == [declared]


def test_the_rendered_unit_carries_no_store_secret(tmp_path: Path) -> None:
    unit = load_units()["host-retention-uv-cache-systemd"]
    branch = tmp_path / "branch"
    revision = make_checkout(branch, entry=unit["entry_file"])
    result = HandlerRegistryUnits(Recorder()).handle(
        request(
            tmp_path,
            unit="host-retention-uv-cache-systemd",
            mode="dry-run",
            project_path=str(branch),
            expected_revision=revision,
        )
    )
    assert result.status == "success", result.stderr
    assert "ONEX_SETTINGS_STORE" not in result.rendered
