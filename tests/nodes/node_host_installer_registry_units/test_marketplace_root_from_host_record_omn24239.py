# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A unit installed with its overlay roots overridden still returns to the canonical clone (OMN-24239).

The host reconcile re-renders a branch install naming only the unit, and the host drift check names the same
reinstall. A unit installed with ``ONEX_SKILL_OVERLAY_ROOTS`` as a path override carries no marketplace root to read
back, so both were refused and the unit stayed on its branch tree. The marketplace root is then read from the Claude
marketplace record of the host itself.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from omnimarket.handlers.rules_overlay_root_declared import OVERLAYS_REPO
from omnimarket.models.overlay_keys import (
    ModelLabHostClone,
    ModelLabHostRow,
    ModelLabHostsTable,
)
from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    HandlerRegistryUnits,
    load_units,
)
from omnimarket.nodes.node_host_installer_registry_units.models.model_registry_units import (
    ModelRegistryUnitsRequest,
    ModelRegistryUnitsResult,
)
from tests.nodes.node_host_installer_registry_units import (
    test_registry_units_systemd as base,
)

pytestmark = pytest.mark.unit

ROOTS = "ONEX_SKILL_OVERLAY_ROOTS"
# The path the unit's own declaration reads under the marketplace root.
PLUGIN_ROOT_PATH = load_units()[base.UNIT]["environment"][ROOTS].split(
    "{marketplace_root}/"
)[1]
CLONE = OVERLAYS_REPO.split("/")[1]
REFUSAL = f"{ROOTS} names {{marketplace_root}}, which this request does not set"


@pytest.fixture(autouse=True)
def linux_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        f"{base.HANDLER}.interpreter_present", lambda path: path == base.LINUX_PYTHON
    )
    monkeypatch.setattr(
        "shutil.which", lambda name: "/usr/bin/uv" if name == "uv" else None
    )


def marketplace(tmp_path: Path, name: str, *, holds_path: bool = True) -> Path:
    root = tmp_path / "home" / ".claude/plugins/marketplaces" / name
    (root / PLUGIN_ROOT_PATH if holds_path else root).mkdir(parents=True)
    return root


def register(tmp_path: Path, **locations: Path) -> None:
    record = tmp_path / "home" / ".claude/plugins/known_marketplaces.json"
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(
        json.dumps({n: {"installLocation": str(p)} for n, p in locations.items()}),
        encoding="utf-8",
    )


def installed_branch_unit(tmp_path: Path, roots: str) -> None:
    """The service a branch install with an overridden overlay roots variable left on the host."""
    base.make_checkout(tmp_path / "omni" / "omnimarket")
    unit_dir = tmp_path / "home" / ".config/systemd/user"
    unit_dir.mkdir(parents=True)
    (unit_dir / f"{base.LABEL}.service").write_text(
        f'[Service]\nEnvironment="{ROOTS}={roots}" "LAB_WORK_HOST_NAME=lab-host" '
        f'"ONEX_WORKSPACE_CONFIG_ROOT={tmp_path}/ws"\n',
        encoding="utf-8",
    )


def reinstall(tmp_path: Path, **named: str) -> ModelRegistryUnitsResult:
    """The request the host reconcile sends: the unit, the home and the registry root."""
    table = ModelLabHostsTable(
        hosts=(
            ModelLabHostRow(
                name="lab-host",
                target="lab-host.invalid",
                clones=(
                    ModelLabHostClone(
                        repo=OVERLAYS_REPO,
                        ref="main",
                        path=f"$OMNI_HOME/../{CLONE}",
                    ),
                ),
            ),
        )
    )
    request = ModelRegistryUnitsRequest(
        unit=base.UNIT,
        mode="install",
        home=str(tmp_path / "home"),
        registry_root=str(tmp_path / "omni"),
        **named,
    )
    return HandlerRegistryUnits(base.Recorder(), hosts=lambda: table).handle(request)


BRANCH_ROOTS = "/srv/omni/.onex_state/branch-roots/T/abc:/srv/roots"


def test_reinstall_takes_the_one_registered_marketplace_that_holds_the_overlays(
    tmp_path: Path,
) -> None:
    holder = marketplace(tmp_path, "ours")
    other = marketplace(tmp_path, "tools", holds_path=False)
    register(tmp_path, ours=holder, tools=other)
    installed_branch_unit(tmp_path, BRANCH_ROOTS)

    result = reinstall(tmp_path)

    assert result.status == "success", result.stderr
    assert result.project_is_canonical
    roots = f"{tmp_path}/{CLONE}/{CLONE}:{holder}/{PLUGIN_ROOT_PATH}"
    assert f'"{ROOTS}={roots}"' in result.rendered
    assert "branch-roots" not in result.rendered
    assert f'"--project" "{tmp_path}/omni/omnimarket"' in result.rendered


@pytest.mark.parametrize("holders", [0, 2])
def test_error_reinstall_is_refused_when_the_record_names_no_single_marketplace(
    tmp_path: Path, holders: int
) -> None:
    locations = {
        f"m{i}": marketplace(tmp_path, f"m{i}", holds_path=i < holders)
        for i in range(2)
    }
    register(tmp_path, **locations)
    installed_branch_unit(tmp_path, BRANCH_ROOTS)

    result = reinstall(tmp_path)

    assert result.status == "failure"
    assert REFUSAL in result.stderr


@pytest.mark.parametrize("record", [None, "not json", "[1]", '{"ours": 3}'])
def test_error_reinstall_is_refused_without_a_readable_marketplace_record(
    tmp_path: Path, record: str | None
) -> None:
    marketplace(tmp_path, "ours")
    if record is not None:
        (tmp_path / "home/.claude/plugins/known_marketplaces.json").write_text(
            record, encoding="utf-8"
        )
    installed_branch_unit(tmp_path, BRANCH_ROOTS)

    result = reinstall(tmp_path)

    assert result.status == "failure"
    assert REFUSAL in result.stderr


def test_a_named_marketplace_root_wins_over_the_record(tmp_path: Path) -> None:
    register(tmp_path, ours=marketplace(tmp_path, "ours"))
    installed_branch_unit(tmp_path, BRANCH_ROOTS)

    result = reinstall(tmp_path, marketplace_root=str(tmp_path / "named"))

    assert result.status == "success", result.stderr
    assert f"{tmp_path}/named/{PLUGIN_ROOT_PATH}" in result.rendered
