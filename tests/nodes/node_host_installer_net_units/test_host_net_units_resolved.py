# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_host_installer_net_units: a systemd-resolved drop-in declared as data (a second resolver beside the gateway).

The gateway's DNS service stopped answering every lab host at the same second on 2026-12-16 (OMN-19998); a host whose only
resolver is the gateway cannot resolve any name while it is down. A global ``DNS=`` entry is queried in parallel with the
link's servers, so the declaration is a drop-in under ``/etc/systemd/resolved.conf.d/``. The kind restarts ``systemd-resolved``
and never disables it, on install or on uninstall.

Every payload, host name and address below is fixture input written into a temporary overlay; the node holds none.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_host_installer_net_units.handlers.handler_net_units import (
    HandlerNetUnits,
)
from omnimarket.nodes.node_host_installer_net_units.models.model_net_units import (
    ModelNetUnitsRequest,
)

DESTINATION = "/etc/systemd/resolved.conf.d/10-fixture-fallback-dns.conf"
PAYLOAD = "[Resolve]\nDNS=192.0.2.1 192.0.2.2\n"


def fixture_document(destination: str = DESTINATION) -> dict[str, Any]:
    return {
        "schema": "host_net_units.v1",
        "units": {
            "fallback-dns": {
                "kind": "resolved-dropin",
                "platform": "linux",
                "hosts": ["pool-a"],
                "files": [
                    {"content": PAYLOAD, "destination": destination, "mode": "0644"}
                ],
            }
        },
    }


def make_overlay(path: Path, document: dict[str, Any]) -> Path:
    path.mkdir(parents=True)
    (path / "units.yaml").write_text(yaml.safe_dump(document))
    return path


class FakeHost:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def __call__(self, argv: list[str]) -> subprocess.CompletedProcess[str]:
        self.calls.append(argv)
        if argv[:2] == ["systemctl", "is-active"]:
            return subprocess.CompletedProcess(argv, 0, "active\n", "")
        return subprocess.CompletedProcess(argv, 0, "", "")


def handler(host: FakeHost, fs: Path) -> HandlerNetUnits:
    return HandlerNetUnits(run=host, system=lambda: "Linux", sudo=[], fs_root=fs)


def request(overlay: Path, mode: str = "install") -> ModelNetUnitsRequest:
    return ModelNetUnitsRequest.model_validate(
        {
            "unit": "fallback-dns",
            "mode": mode,
            "host_name": "pool-a",
            "overlay_root": str(overlay),
        }
    )


def systemctl_calls(host: FakeHost) -> list[list[str]]:
    return [call[1:] for call in host.calls if call[0] == "systemctl"]


def test_resolved_dropin_installs_then_restarts_resolved_and_never_disables_it(
    tmp_path: Path,
) -> None:
    overlay = make_overlay(tmp_path / "overlay", fixture_document())
    fs = tmp_path / "fs"
    host = FakeHost()
    result = handler(host, fs).handle(request(overlay))
    assert result.status == "success", result.stderr
    assert result.changed is True
    assert (fs / DESTINATION.lstrip("/")).read_bytes() == PAYLOAD.encode()
    calls = systemctl_calls(host)
    assert ["restart", "systemd-resolved.service"] in calls
    assert not any(call[0] in ("disable", "stop", "enable") for call in calls)


def test_resolved_dropin_second_install_writes_and_restarts_nothing(
    tmp_path: Path,
) -> None:
    overlay = make_overlay(tmp_path / "overlay", fixture_document())
    fs = tmp_path / "fs"
    host = FakeHost()
    handler(host, fs).handle(request(overlay))
    host.calls.clear()
    again = handler(host, fs).handle(request(overlay))
    assert again.status == "success", again.stderr
    assert again.changed is False
    assert again.stdout.startswith("no change:")
    assert ["restart", "systemd-resolved.service"] not in systemctl_calls(host)


def test_resolved_dropin_uninstall_removes_the_file_and_restarts_resolved(
    tmp_path: Path,
) -> None:
    overlay = make_overlay(tmp_path / "overlay", fixture_document())
    fs = tmp_path / "fs"
    host = FakeHost()
    handler(host, fs).handle(request(overlay))
    host.calls.clear()
    result = handler(host, fs).handle(request(overlay, "uninstall"))
    assert result.status == "success", result.stderr
    assert not (fs / DESTINATION.lstrip("/")).exists()
    calls = systemctl_calls(host)
    assert ["restart", "systemd-resolved.service"] in calls
    assert not any(call[0] in ("disable", "stop") for call in calls)


def test_resolved_dropin_status_reads_identical_and_resolved_active(
    tmp_path: Path,
) -> None:
    overlay = make_overlay(tmp_path / "overlay", fixture_document())
    fs = tmp_path / "fs"
    host = FakeHost()
    handler(host, fs).handle(request(overlay))
    result = handler(host, fs).handle(request(overlay, "status"))
    assert result.status == "success", result.stderr
    assert f"identical {DESTINATION}" in result.stdout
    assert "systemd-resolved.service active" in result.stdout


def test_resolved_dropin_outside_its_directory_is_refused(tmp_path: Path) -> None:
    overlay = make_overlay(
        tmp_path / "overlay", fixture_document("/etc/systemd/system/fallback.conf")
    )
    result = handler(FakeHost(), tmp_path / "fs").handle(request(overlay))
    assert result.status == "refused"
    assert result.reason == "destination-not-allowed"
    assert not (tmp_path / "fs" / "etc/systemd/system/fallback.conf").exists()


def test_resolved_dropin_without_the_conf_suffix_is_refused(tmp_path: Path) -> None:
    overlay = make_overlay(
        tmp_path / "overlay",
        fixture_document("/etc/systemd/resolved.conf.d/10-fallback"),
    )
    result = handler(FakeHost(), tmp_path / "fs").handle(request(overlay))
    assert result.status == "refused"
    assert result.reason == "destination-not-allowed"


# AC2 (OMN-27754): the resolver addresses come from the declared lab fallback DNS setting, not from the unit's own text.
TEMPLATE = "[Resolve]\nDNS=__FALLBACK_DNS__\n"


def rendered_document() -> dict[str, Any]:
    document = fixture_document()
    document["units"]["fallback-dns"]["files"] = [
        {
            "content": TEMPLATE,
            "destination": DESTINATION,
            "mode": "0644",
            "render": "fallback-dns",
        }
    ]
    return document


def install_from_setting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, setting: dict[str, Any] | None
) -> tuple[Any, Path]:
    """Install through the handler's own setting read: no store is declared, so the declared overlay root answers."""
    monkeypatch.delenv("ONEX_SETTINGS_STORE_KIND", raising=False)
    root = tmp_path / "declared"
    (root / "node_host_installer_net_units").mkdir(parents=True)
    if setting is not None:
        (root / "node_host_installer_net_units" / "overlay.yaml").write_text(
            yaml.safe_dump(setting)
        )
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(root))
    overlay = make_overlay(tmp_path / "overlay", rendered_document())
    fs = tmp_path / "fs"
    return handler(FakeHost(), fs).handle(request(overlay)), fs / DESTINATION.lstrip(
        "/"
    )


def declared(name: str, *servers: str) -> dict[str, Any]:
    return {"lab_fallback_dns_hosts": [{"name": name, "servers": list(servers)}]}


@pytest.mark.parametrize("servers", [("198.51.100.7",), ("203.0.113.5", "192.0.2.9")])
def test_resolved_dropin_names_the_resolvers_the_setting_declares_for_the_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, servers: tuple[str, ...]
) -> None:
    result, written = install_from_setting(
        tmp_path, monkeypatch, declared("pool-a", *servers)
    )
    assert result.status == "success", result.stderr
    assert written.read_text() == f"[Resolve]\nDNS={' '.join(servers)}\n"


def test_resolved_dropin_for_a_host_the_setting_does_not_name_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result, written = install_from_setting(
        tmp_path, monkeypatch, declared("pool-b", "198.51.100.7")
    )
    assert result.status == "refused"
    assert result.reason == "fallback-dns-host-not-declared"
    assert not written.exists()


def test_resolved_dropin_with_no_declared_setting_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result, written = install_from_setting(tmp_path, monkeypatch, None)
    assert result.status == "refused"
    assert result.reason == "fallback-dns-setting-unreadable"
    assert not written.exists()
