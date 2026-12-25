# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The host reconcile refuses, by name, an installed unit that lacks a required input (OMN-27963)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.test_host_reconcile_effect import setup_workspace
from tests.test_host_reconcile_pinned_trees import _tick

UNIT = "scenario-r9-systemd"
LABEL = "onex-delegation-scenario-r9"

pytestmark = pytest.mark.unit


def _install(root: Path, home: Path, names: tuple[str, ...]) -> None:
    record = root / ".onex_state/delegation-scenario-r9" / f"{UNIT}.installed.json"
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(
        json.dumps(
            {
                "unit": UNIT,
                "label": LABEL,
                "project": str(root / "omnimarket"),
                "project_is_canonical": True,
            }
        ),
        encoding="utf-8",
    )
    service = home / ".config/systemd/user" / f"{LABEL}.service"
    service.parent.mkdir(parents=True, exist_ok=True)
    line = " ".join(f'"{name}=x"' for name in names)
    service.write_text(f"[Service]\nEnvironment={line}\n", encoding="utf-8")


@pytest.mark.parametrize(
    ("names", "expected"),
    [
        (("ONEX_HOST_NAME", "ONEX_DEV_READINESS_HOST"), 2),
        (
            (
                "ONEX_HOST_NAME",
                "ONEX_DEV_READINESS_HOST",
                "ONEX_DEV_READINESS_PORT",
            ),
            0,
        ),
    ],
    ids=["port-missing", "port-present"],
)
def test_the_tick_refuses_an_installed_unit_by_name(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    names: tuple[str, ...],
    expected: int,
) -> None:
    root = setup_workspace(tmp_path, monkeypatch)
    home = tmp_path / "unit-home"
    monkeypatch.setenv("HOME", str(home))
    _install(root, home, names)

    code, receipt = _tick(root)

    refused = [
        line for line in receipt["diagnostics"] if line.startswith("REFUSED MISSING")
    ]
    assert code == expected
    assert bool(refused) is bool(expected)
    if refused:
        assert f"unit={UNIT} names=ONEX_DEV_READINESS_PORT:" in refused[0]
