# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_host_installer_registry_units: the host retention units carry an optional archive root (OMN-26097).

The installed unit on h053 had no ONEX_RETENTION_ARCHIVE_ROOT, so every archive class kept every entry with the
reason archive_unavailable. The unit now declares the root as an optional input, and an install refuses a value
that is not an existing directory.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    HandlerRegistryUnits,
    load_units,
)
from tests.nodes.node_host_installer_registry_units.test_registry_units import (
    Recorder,
    request,
)

pytestmark = pytest.mark.unit

UNITS = ("host-retention-uv-cache-systemd", "host-retention-uv-cache-launchd")
NAME = "ONEX_RETENTION_ARCHIVE_ROOT"


@pytest.mark.parametrize("name", UNITS)
def test_golden_the_unit_declares_the_archive_root_as_an_optional_directory_input(
    name: str,
) -> None:
    unit = load_units()[name]
    assert unit["environment_inputs"][NAME] == "retention_archive_root"
    assert NAME not in unit["required_environment_inputs"]
    assert unit["directory_environment_inputs"] == [NAME]


@pytest.mark.parametrize("name", UNITS)
def test_a_given_archive_root_is_persisted_in_the_unit_environment(
    tmp_path: Path, name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(NAME, raising=False)
    archive = tmp_path / "archive"
    archive.mkdir()
    unit = load_units()[name]
    filled = HandlerRegistryUnits(Recorder()).environment(
        request(
            tmp_path,
            unit=name,
            mode="install",
            host_name="host-a",
            retention_archive_root=str(archive),
        ),
        unit,
    )
    assert filled[NAME] == str(archive)


@pytest.mark.parametrize("name", UNITS)
def test_no_archive_root_installs_without_the_variable(
    tmp_path: Path, name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(NAME, raising=False)
    unit = load_units()[name]
    filled = HandlerRegistryUnits(Recorder()).environment(
        request(tmp_path, unit=name, mode="install", host_name="host-a"), unit
    )
    assert NAME not in filled


@pytest.mark.parametrize("name", UNITS)
def test_error_an_install_refuses_an_archive_root_that_is_not_a_directory(
    tmp_path: Path, name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(NAME, raising=False)
    unit = load_units()[name]
    handler = HandlerRegistryUnits(Recorder())
    missing = tmp_path / "no-such-folder"
    with pytest.raises(ValueError, match="is not an existing directory"):
        handler.environment(
            request(
                tmp_path,
                unit=name,
                mode="install",
                retention_archive_root=str(missing),
            ),
            unit,
        )
    a_file = tmp_path / "a-file"
    a_file.write_text("x", encoding="utf-8")
    with pytest.raises(ValueError, match="is not an existing directory"):
        handler.environment(
            request(
                tmp_path,
                unit=name,
                mode="install",
                retention_archive_root=str(a_file),
            ),
            unit,
        )
