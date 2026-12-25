# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An installed unit gets a ledger path only when its program still needs one (OMN-28309)."""

from __future__ import annotations

import os
import plistlib
import re
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from omnimarket.nodes.node_host_installer_registry_units.handlers import (
    handler_registry_units as installer,
)
from omnimarket.nodes.node_host_installer_registry_units.models.model_registry_units import (
    ModelCopiedUnitPayload,
    ModelRegistryUnitsRequest,
)
from tests.nodes.node_host_installer_registry_units.test_copied_units import (
    handler as copied_handler,
)
from tests.nodes.node_host_installer_registry_units.test_copied_units import (
    request as copied_request,
)
from tests.nodes.node_host_installer_registry_units.test_copied_units import (
    source_tree,
)

# A variable that names a ledger path or file, and any markdown file named as a ledger.
LEDGER_FILE = re.compile(r"LEDGER\w*_(PATH|FILE)\b|(?i:ledger[\w-]*\.md)")

# Units whose program still opens the ledger file, with that program. The list only shrinks:
# a unit leaves it in the change that moves its program to the store.
PATH_NEEDERS = {
    "factory-floor-publish": "node_work_ledger_append_effect.runtime_join_j5 reads the file (join_j5 step)",
    "floor-alarm": "the merge-drain floor_alarm.py takes --ledger and reads the file",
    "host-drift-owner-dispatch-systemd": "the drift dispatch adapter passes the path to lane-brief",
    "work-ledger-parity-receipt": "node_work_ledger_parity_receipt_effect compares the file with the store",
}


def declared_units_handler(
    monkeypatch: pytest.MonkeyPatch,
) -> installer.HandlerRegistryUnits:
    """One handler over the declared units, with no ledger variable inherited from the shell."""
    for variable in list(os.environ):
        if LEDGER_FILE.search(variable):
            monkeypatch.delenv(variable)
    monkeypatch.setattr(installer, "declared_overlay_root", lambda *_: "/srv/roots")
    table = SimpleNamespace(model_dump=lambda **_: {})
    monkeypatch.setattr(installer, "default_hosts", lambda: table)
    return installer.HandlerRegistryUnits()


def rendered_environment(
    handler: installer.HandlerRegistryUnits, name: str
) -> dict[str, str]:
    """The environment the installer renders for one unit when every request input is given."""
    request = ModelRegistryUnitsRequest(
        unit=name,
        mode="dry-run",
        home="/srv/home",
        registry_root="/srv/registry",
        workspace_config_root="/srv/config",
        plans_path="/srv/plans",
        marketplace_root="/srv/marketplace",
        host_name="lab-host",
        ledger_host_name="lab-host",
        ledger_path="/srv/ledger/LEDGER.md",
    )
    return handler.environment(request, handler.units[name])


def names_ledger_file(environment: dict[str, str]) -> bool:
    return any(
        LEDGER_FILE.search(key) or LEDGER_FILE.search(value)
        for key, value in environment.items()
    )


def test_registry_units_render_no_ledger_file(monkeypatch: pytest.MonkeyPatch) -> None:
    handler = declared_units_handler(monkeypatch)
    handed = {
        name: rendered_environment(handler, name)
        for name in handler.units
        if name not in PATH_NEEDERS
    }
    assert [name for name, env in handed.items() if names_ledger_file(env)] == []


def test_registry_units_render_no_ledger_file_into_a_copied_unit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A copied unit whose payload arguments name no ledger is rendered without one."""
    validate = ModelCopiedUnitPayload.model_validate

    def without_ledger(document: Any) -> ModelCopiedUnitPayload:
        payload = validate(document)
        return payload.model_copy(update={"arguments": ["--state-dir", "{state}"]})

    monkeypatch.setattr(ModelCopiedUnitPayload, "model_validate", without_ledger)
    monkeypatch.setenv("OMNI_HOME", str(tmp_path / "registry"))
    source = source_tree(tmp_path)
    result = copied_handler([]).handle(copied_request(tmp_path, source))

    assert result.exit_code == 0, result.stderr
    plist = plistlib.loads(result.rendered.encode())
    assert plist["ProgramArguments"][0] == sys.executable
    assert not names_ledger_file(plist["EnvironmentVariables"])
    assert not any(LEDGER_FILE.search(word) for word in plist["ProgramArguments"])


def test_registry_units_ledger_path_needers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The units handed a ledger file are exactly the listed ones."""
    handler = declared_units_handler(monkeypatch)
    handed = {
        name
        for name in handler.units
        if names_ledger_file(rendered_environment(handler, name))
    }
    monkeypatch.setenv("OMNI_HOME", str(tmp_path / "registry"))
    copied = copied_handler([]).handle(copied_request(tmp_path, source_tree(tmp_path)))
    assert copied.exit_code == 0, copied.stderr
    plist = plistlib.loads(copied.rendered.encode())
    if names_ledger_file(plist["EnvironmentVariables"]):
        handed.add("floor-alarm")
    assert handed == set(PATH_NEEDERS)
