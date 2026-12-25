# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_host_installer_net_units: the PostgreSQL server binaries as a declared host capability.

The declaration (overlay ``units.yaml``) names the hosts that must carry ``initdb`` and ``pg_ctl`` and the one server
package that provides them; the installer refuses a host the declaration does not list, installs only a package the
contract allows, and reads each binary back as one typed record. Host names and paths are fixture input.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import yaml

from omnimarket.nodes.node_host_installer_net_units.handlers.handler_net_units import (
    HandlerNetUnits,
)
from omnimarket.nodes.node_host_installer_net_units.models.model_net_units import (
    ModelNetUnitsRequest,
)

BIN_DIR = "usr/lib/postgresql/16/bin"
COMMAND_DIR = "usr/local/bin"
DROPIN = "etc/postgresql-common/createcluster.d/onex-no-default-cluster.conf"


def fixture_document(package: str = "postgresql-16") -> dict[str, Any]:
    return {
        "schema": "host_net_units.v1",
        "units": {
            "postgres-server": {
                "kind": "server-package",
                "platform": "linux",
                "hosts": ["pool-a"],
                "package": package,
                "binaries": ["initdb", "pg_ctl"],
            }
        },
    }


def make_overlay(path: Path, document: dict[str, Any]) -> Path:
    path.mkdir(parents=True)
    (path / "units.yaml").write_text(yaml.safe_dump(document))
    return path


class FakeHost:
    """Runs no command; ``apt-get install`` places the binaries under the fake root when ``provides`` is set."""

    def __init__(self, fs: Path, provides: bool = True) -> None:
        self.fs = fs
        self.provides = provides
        self.calls: list[list[str]] = []
        self.dropin_at_install = False

    def __call__(self, argv: list[str]) -> subprocess.CompletedProcess[str]:
        self.calls.append(argv)
        if "apt-get" in argv and "install" in argv and self.provides:
            place_binaries(self.fs)
        if argv[:2] == ["sh", "-c"]:
            # `command -v` on the fake host: only the command directory is on its PATH.
            on_path = self.fs / COMMAND_DIR / argv[-1]
            if on_path.exists():
                return subprocess.CompletedProcess(
                    argv, 0, f"/{COMMAND_DIR}/{argv[-1]}\n", ""
                )
            return subprocess.CompletedProcess(argv, 1, "", "")
        if argv[0] == "ln":
            link = self.fs / argv[-1].lstrip("/")
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(self.fs / argv[-2].lstrip("/"))
        if argv[0] == "apt-get":
            # The package manager runs after the cluster drop-in is in place.
            self.dropin_at_install = (self.fs / DROPIN).is_file()
        return subprocess.CompletedProcess(argv, 0, "", "")


def place_binaries(fs: Path, names: tuple[str, ...] = ("initdb", "pg_ctl")) -> None:
    folder = fs / BIN_DIR
    folder.mkdir(parents=True, exist_ok=True)
    for name in names:
        (folder / name).write_text("#!/bin/sh\n")
        (folder / name).chmod(0o755)


def link_binaries(fs: Path, names: tuple[str, ...] = ("initdb", "pg_ctl")) -> None:
    (fs / COMMAND_DIR).mkdir(parents=True, exist_ok=True)
    for name in names:
        (fs / COMMAND_DIR / name).symlink_to(fs / BIN_DIR / name)


def handler(host: FakeHost, fs: Path, system: str = "Linux") -> HandlerNetUnits:
    return HandlerNetUnits(run=host, system=lambda: system, sudo=[], fs_root=fs)


def request(
    overlay: Path, mode: str = "install", host_name: str = "pool-a"
) -> ModelNetUnitsRequest:
    return ModelNetUnitsRequest.model_validate(
        {
            "unit": "postgres-server",
            "mode": mode,
            "host_name": host_name,
            "overlay_root": str(overlay),
        }
    )


def apt_calls(host: FakeHost) -> list[list[str]]:
    return [call for call in host.calls if "apt-get" in call]


def test_host_installer_postgres_capability_refuses_a_host_the_declaration_does_not_list(
    tmp_path: Path,
) -> None:
    overlay = make_overlay(tmp_path / "overlay", fixture_document())
    host = FakeHost(tmp_path / "fs")
    result = handler(host, tmp_path / "fs").handle(request(overlay, host_name="pool-z"))
    assert result.status == "refused"
    assert result.reason == "host-not-declared"
    assert apt_calls(host) == []


def test_host_installer_postgres_capability_refuses_a_host_that_is_not_linux(
    tmp_path: Path,
) -> None:
    overlay = make_overlay(tmp_path / "overlay", fixture_document())
    host = FakeHost(tmp_path / "fs")
    result = handler(host, tmp_path / "fs", system="Darwin").handle(request(overlay))
    assert result.status == "refused"
    assert result.reason == "platform-not-linux"
    assert apt_calls(host) == []


def test_host_installer_postgres_capability_refuses_a_package_the_contract_does_not_allow(
    tmp_path: Path,
) -> None:
    overlay = make_overlay(tmp_path / "overlay", fixture_document("curl; reboot"))
    host = FakeHost(tmp_path / "fs")
    result = handler(host, tmp_path / "fs").handle(request(overlay))
    assert result.status == "refused"
    assert result.reason == "package-not-allowed"
    assert apt_calls(host) == []


def test_host_installer_postgres_capability_installs_the_package_and_reads_both_present(
    tmp_path: Path,
) -> None:
    overlay = make_overlay(tmp_path / "overlay", fixture_document())
    fs = tmp_path / "fs"
    host = FakeHost(fs)
    result = handler(host, fs).handle(request(overlay))
    assert result.status == "success", result.stderr
    assert result.changed is True
    install = apt_calls(host)[-1]
    assert install[-1] == "postgresql-16"
    assert result.capability is not None
    assert result.capability.present is True
    assert result.capability.missing == []


def test_postgres_capability_readback_names_the_missing_binary(
    tmp_path: Path,
) -> None:
    overlay = make_overlay(tmp_path / "overlay", fixture_document())
    fs = tmp_path / "fs"
    place_binaries(fs, ("pg_ctl",))
    result = handler(FakeHost(fs), fs).handle(request(overlay, "status"))
    assert result.status == "failure"
    record = result.capability
    assert record is not None
    assert record.host_name == "pool-a"
    assert record.present is False
    assert record.missing == ["initdb"]
    by_name = {reading.name: reading for reading in record.binaries}
    assert by_name["pg_ctl"].present is True
    assert by_name["pg_ctl"].path.endswith("/pg_ctl")
    assert by_name["initdb"].present is False
    assert "initdb" in result.stdout


def test_postgres_capability_readback_of_a_host_with_both_reads_present(
    tmp_path: Path,
) -> None:
    overlay = make_overlay(tmp_path / "overlay", fixture_document())
    fs = tmp_path / "fs"
    place_binaries(fs)
    link_binaries(fs)
    result = handler(FakeHost(fs), fs).handle(request(overlay, "status"))
    assert result.status == "success", result.stderr
    assert result.capability is not None
    assert all(r.on_path for r in result.capability.binaries)
    assert result.capability.present is True
    assert [r.name for r in result.capability.binaries] == ["initdb", "pg_ctl"]


def test_postgres_capability_readback_dry_run_installs_nothing_and_names_missing(
    tmp_path: Path,
) -> None:
    overlay = make_overlay(tmp_path / "overlay", fixture_document())
    fs = tmp_path / "fs"
    host = FakeHost(fs)
    result = handler(host, fs).handle(request(overlay, "dry-run"))
    assert result.status == "success"
    assert result.changed is True
    assert result.capability is not None
    assert result.capability.missing == ["initdb", "pg_ctl"]
    assert apt_calls(host) == []


def test_host_installer_postgres_capability_install_that_leaves_a_binary_missing_fails(
    tmp_path: Path,
) -> None:
    overlay = make_overlay(tmp_path / "overlay", fixture_document())
    fs = tmp_path / "fs"
    result = handler(FakeHost(fs, provides=False), fs).handle(request(overlay))
    assert result.status == "failure"
    assert result.capability is not None
    assert result.capability.missing == ["initdb", "pg_ctl"]


def test_host_installer_postgres_capability_already_present_installs_nothing(
    tmp_path: Path,
) -> None:
    overlay = make_overlay(tmp_path / "overlay", fixture_document())
    fs = tmp_path / "fs"
    place_binaries(fs)
    link_binaries(fs)
    host = FakeHost(fs)
    result = handler(host, fs).handle(request(overlay))
    assert result.status == "success"
    assert result.changed is False
    assert result.stdout.startswith("no change:")
    assert apt_calls(host) == []


def test_host_installer_postgres_capability_puts_both_binaries_on_path(
    tmp_path: Path,
) -> None:
    overlay = make_overlay(tmp_path / "overlay", fixture_document())
    fs = tmp_path / "fs"
    host = FakeHost(fs)
    result = handler(host, fs).handle(request(overlay))
    assert result.status == "success", result.stderr
    assert (fs / COMMAND_DIR / "initdb").is_symlink()
    assert (fs / COMMAND_DIR / "pg_ctl").is_symlink()
    assert result.capability is not None
    assert [r.path for r in result.capability.binaries] == [
        "/usr/local/bin/initdb",
        "/usr/local/bin/pg_ctl",
    ]
    assert all(r.on_path for r in result.capability.binaries)


def test_host_installer_postgres_capability_links_a_packaged_server_without_reinstalling(
    tmp_path: Path,
) -> None:
    overlay = make_overlay(tmp_path / "overlay", fixture_document())
    fs = tmp_path / "fs"
    place_binaries(fs)
    host = FakeHost(fs)
    result = handler(host, fs).handle(request(overlay))
    assert result.status == "success", result.stderr
    assert result.changed is True
    assert apt_calls(host) == []
    assert (fs / COMMAND_DIR / "initdb").is_symlink()


def test_host_installer_postgres_capability_creates_no_default_cluster(
    tmp_path: Path,
) -> None:
    overlay = make_overlay(tmp_path / "overlay", fixture_document())
    fs = tmp_path / "fs"
    host = FakeHost(fs)
    result = handler(host, fs).handle(request(overlay))
    assert result.status == "success", result.stderr
    assert host.dropin_at_install is True
    assert (fs / DROPIN).read_text() == "create_main_cluster = false\n"


def test_postgres_capability_readback_of_a_packaged_server_off_path_fails(
    tmp_path: Path,
) -> None:
    overlay = make_overlay(tmp_path / "overlay", fixture_document())
    fs = tmp_path / "fs"
    place_binaries(fs)
    result = handler(FakeHost(fs), fs).handle(request(overlay, "status"))
    assert result.status == "failure"
    assert result.capability is not None
    assert result.capability.present is True
    assert [r.on_path for r in result.capability.binaries] == [False, False]
    assert "not on PATH" in result.stdout


def test_host_installer_postgres_capability_uninstall_is_refused(
    tmp_path: Path,
) -> None:
    overlay = make_overlay(tmp_path / "overlay", fixture_document())
    host = FakeHost(tmp_path / "fs")
    result = handler(host, tmp_path / "fs").handle(request(overlay, "uninstall"))
    assert result.status == "refused"
    assert result.reason == "uninstall-not-supported"
    assert apt_calls(host) == []


def test_host_installer_postgres_capability_entrypoint_refuses_an_unlisted_host(
    tmp_path: Path,
) -> None:
    """The node as deployed (`python -m`, request on stdin): an unlisted host exits 2 with the typed reason."""
    import json
    import sys

    overlay = make_overlay(tmp_path / "overlay", fixture_document())
    body = request(overlay, "status", host_name="pool-z").model_dump_json()
    done = subprocess.run(
        [sys.executable, "-m", "omnimarket.nodes.node_host_installer_net_units"],
        input=body,
        capture_output=True,
        text=True,
        check=False,
    )
    reading = json.loads(done.stdout)
    assert done.returncode == 2, done.stderr
    assert reading["status"] == "refused"
    assert reading["reason"] == "host-not-declared"
