# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_host_installer_registry_units: the cloud ingest door's HTTPS front is a declared host unit (OMN-25549).

The dev runtime serves the batch ingest door on its plain-http port, so the lab proof stopped at its third step: nothing
declared an HTTPS front, and the only tailscale serve fronts were hand commands. The ``cloud-ingest-https-front`` unit
declares them: the door's front is path-scoped to the door's mount (never the root, so the health and admin routes stay
unexposed), the principal issuer's front rides in the same declaration, an install applies only what the host's
``tailscale serve status`` lacks and reads it back, and ``--status`` is the drift reading.
"""

from __future__ import annotations

import copy
import json
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    HandlerRegistryUnits,
    load_units,
)
from omnimarket.nodes.node_host_installer_registry_units.handlers.serve_front_unit import (
    run_serve_fronts,
)
from omnimarket.nodes.node_host_installer_registry_units.models.model_registry_units import (
    ModelRegistryUnitsRequest,
)

pytestmark = pytest.mark.unit

UNIT = "cloud-ingest-https-front"
MOUNT = "/v1/gateway/batch-ingest"
DOOR_TARGET = f"http://127.0.0.1:8085{MOUNT}"
ISSUER_UPSTREAM = "http://127.0.0.1:18443"
DNS = "node.example.test"


class FakeTailscale:
    """A tailscale whose serve table the install commands edit and ``serve status --json`` reads back."""

    def __init__(self, web: dict[str, Any] | None = None, code: int = 0) -> None:
        self.web: dict[str, Any] = web or {}
        self.code = code
        self.calls: list[list[str]] = []

    def __call__(self, argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
        argv = list(argv)
        self.calls.append(argv)
        if argv[-3:] == ["serve", "status", "--json"]:
            return subprocess.CompletedProcess(
                argv, 0, json.dumps({"Web": self.web}), ""
            )
        if self.code:
            return subprocess.CompletedProcess(argv, self.code, "", "refused")
        port = next(a for a in argv if a.startswith("--https=")).split("=")[1]
        path = next(
            (a.split("=", 1)[1] for a in argv if a.startswith("--set-path=")), "/"
        )
        self.web.setdefault(f"{DNS}:{port}", {"Handlers": {}})["Handlers"][path] = {
            "Proxy": argv[-1]
        }
        return subprocess.CompletedProcess(argv, 0, "", "")

    def applied(self) -> list[list[str]]:
        return [c for c in self.calls if "--bg" in c]


def _request(tmp_path: Path, **kw: Any) -> ModelRegistryUnitsRequest:
    fields: dict[str, Any] = {
        "unit": UNIT,
        "home": str(tmp_path / "home"),
        "registry_root": str(tmp_path / "omni"),
        "serve_upstreams": {"principal-issuer": ISSUER_UPSTREAM},
    }
    fields.update(kw)
    return ModelRegistryUnitsRequest(**fields)


def _handler(tailscale: FakeTailscale) -> HandlerRegistryUnits:
    return HandlerRegistryUnits(tailscale)


def test_the_door_front_is_path_scoped_and_the_issuer_front_rides_with_it() -> None:
    unit = load_units()[UNIT]
    assert unit["kind"] == "tailnet_serve_fronts"
    fronts = {front["name"]: front for front in unit["fronts"]}
    assert fronts["batch-ingest-door"]["set_path"] == MOUNT
    assert fronts["batch-ingest-door"]["upstream_port"] == 8085
    assert fronts["principal-issuer"]["https_port"] == 8443
    assert fronts["principal-issuer"]["target_input"] == "principal-issuer"


def test_dry_run_renders_exactly_the_scoped_command_and_runs_nothing(
    tmp_path: Path,
) -> None:
    tailscale = FakeTailscale()
    result = _handler(tailscale).handle(_request(tmp_path, mode="dry-run"))
    assert result.exit_code == 0, result.stderr
    assert tailscale.calls == []
    lines = result.rendered.splitlines()
    assert f"tailscale serve --bg --https=443 --set-path={MOUNT} {DOOR_TARGET}" in lines
    assert f"tailscale serve --bg --https=8443 {ISSUER_UPSTREAM}" in lines


def test_install_applies_both_fronts_and_reads_them_back(tmp_path: Path) -> None:
    tailscale = FakeTailscale()
    result = _handler(tailscale).handle(_request(tmp_path, mode="install"))
    assert result.exit_code == 0, result.stderr
    assert [c[-1] for c in tailscale.applied()] == [DOOR_TARGET, ISSUER_UPSTREAM]
    assert tailscale.web[f"{DNS}:443"]["Handlers"] == {MOUNT: {"Proxy": DOOR_TARGET}}
    # the door never takes the root path: health and admin routes stay unexposed
    assert "/" not in tailscale.web[f"{DNS}:443"]["Handlers"]


def test_install_is_idempotent(tmp_path: Path) -> None:
    tailscale = FakeTailscale()
    handler = _handler(tailscale)
    assert handler.handle(_request(tmp_path, mode="install")).exit_code == 0
    first = len(tailscale.applied())
    assert handler.handle(_request(tmp_path, mode="install")).exit_code == 0
    assert len(tailscale.applied()) == first


def test_status_reads_drift_against_the_declaration(tmp_path: Path) -> None:
    tailscale = FakeTailscale()
    handler = _handler(tailscale)
    missing = handler.handle(_request(tmp_path, mode="status"))
    assert missing.exit_code == 1
    assert "batch-ingest-door" in missing.stderr
    assert "principal-issuer" in missing.stderr
    handler.handle(_request(tmp_path, mode="install"))
    assert handler.handle(_request(tmp_path, mode="status")).exit_code == 0
    tailscale.web[f"{DNS}:443"]["Handlers"][MOUNT] = {"Proxy": "http://127.0.0.1:1/x"}
    drifted = handler.handle(_request(tmp_path, mode="status"))
    assert drifted.exit_code == 1
    assert "batch-ingest-door" in drifted.stderr
    assert "principal-issuer" not in drifted.stderr


def test_a_failed_serve_command_fails_the_install(tmp_path: Path) -> None:
    result = _handler(FakeTailscale(code=1)).handle(_request(tmp_path, mode="install"))
    assert result.exit_code == 1
    assert "refused" in result.stderr


def test_install_without_the_issuer_upstream_applies_nothing(tmp_path: Path) -> None:
    tailscale = FakeTailscale()
    result = _handler(tailscale).handle(
        _request(tmp_path, mode="install", serve_upstreams={})
    )
    assert result.exit_code == 1
    assert "principal-issuer" in result.stderr
    assert tailscale.applied() == []


@pytest.mark.parametrize("root_path", ["/", ""])
def test_a_scoped_front_refuses_a_root_path(tmp_path: Path, root_path: str) -> None:
    unit = copy.deepcopy(load_units()[UNIT])
    unit["fronts"][0]["set_path"] = root_path
    tailscale = FakeTailscale()
    result = run_serve_fronts(_request(tmp_path, mode="install"), unit, run=tailscale)
    assert result.exit_code == 1
    assert "root" in result.stderr
    assert tailscale.calls == []


def test_a_uninstall_is_not_a_mode_of_the_unit(tmp_path: Path) -> None:
    tailscale = FakeTailscale()
    result = _handler(tailscale).handle(_request(tmp_path, mode="uninstall"))
    assert result.exit_code == 1
    assert tailscale.calls == []


def test_the_command_line_carries_the_issuer_upstream() -> None:
    from omnimarket.nodes.node_host_installer_registry_units.runtime_registry_units_cli import (
        build_request,
    )

    request = build_request(
        [UNIT, "--dry-run", "--serve-upstream", f"principal-issuer={ISSUER_UPSTREAM}"],
        {"OMNI_HOME": "/tmp/omni"},
        "/tmp/home",
    )
    assert request.serve_upstreams == {"principal-issuer": ISSUER_UPSTREAM}


def test_serve_front_handler_passes_the_url_authority_scan() -> None:
    """The URL Authority Gate reads the handler: no unannotated loopback literal (OMN-25549)."""
    from omnibase_core.validation.validator_url_authority import scan_source

    handler = (
        Path(__file__).resolve().parents[3]
        / "src/omnimarket/nodes/node_host_installer_registry_units/handlers/serve_front_unit.py"
    )
    found = scan_source(
        "omnimarket",
        "omnimarket/src/omnimarket/nodes/node_host_installer_registry_units/handlers/serve_front_unit.py",
        handler.read_text(encoding="utf-8"),
    )
    assert found == []
