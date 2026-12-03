# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-25104: the dashboard host install asks the secret store for its row's env file before it reloads.

Failure modes, each a test below: the unit does not load the written file; the install reloads or
restarts before the file is written; a refused, missing or failed write still reloads the unit; the
secret's value reaches the install output; a row with no secret env file installs differently than
before; an unchanged file restarts the service; a rotated secret does not restart it; the health
candidate starts without the file the unit reads; the row fields escape serve mode or take a
relative path.
"""

from __future__ import annotations

import secrets
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

import pytest
import yaml

from omnimarket.models.model_omnidash_host import (
    ModelOmnidashHostOverlay,
    ModelOmnidashHostRow,
)
from omnimarket.models.secret_store.model_secret_env_file import (
    ModelSecretEnvFileReading,
    ModelSecretEnvFileResult,
)
from omnimarket.nodes.node_omnidash_host_effect.handlers import (
    adapter_omnidash_host_install as install_module,
)
from omnimarket.nodes.node_omnidash_host_effect.handlers.adapter_omnidash_host_install import (
    OmnidashHostInstaller,
    load_schedule,
    render_units,
    secret_env_writer,
)
from omnimarket.nodes.node_omnidash_host_effect.handlers.adapter_omnidash_host_system import (
    node_archive,
    serve_candidate,
)
from omnimarket.nodes.node_secret_store_effect.handlers.handler_secret_env_file import (
    _assignment,
)
from tests.test_omnidash_host_effect import row, serve_row
from tests.unit.nodes.node_secret_store_effect.test_handler_secret_store import (
    _FakeSecretStore,
    _handler,
)

pytestmark = pytest.mark.unit

_NAME = "KEYCLOAK_CLIENT_SECRET"
Status = Literal["written", "refused", "missing", "failed"]


def secret_row(tmp_path: Path, **overrides: object) -> ModelOmnidashHostRow:
    values: dict[str, object] = {
        "secret_env_file": str(
            tmp_path / "home" / ".config" / "omnidash" / "secret.env"
        ),
        "secret_env_name": _NAME,
    }
    values.update(overrides)
    return serve_row(tmp_path, **values)


class FakeWriter:
    """Stands in for the secret store's write_env_file; records when it ran among the systemd calls."""

    def __init__(self, log: list[str], status: Status = "written") -> None:
        self.log = log
        self.status: Status = status
        self.value = "kc-" + secrets.token_hex(16)
        self.hosts: list[str] = []

    def __call__(self, host: ModelOmnidashHostRow) -> ModelSecretEnvFileResult:
        self.hosts.append(host.name)
        self.log.append("write_env_file")
        if self.status == "written":
            path = Path(host.secret_env_file)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"{_NAME}={self.value}\n", encoding="utf-8")
        present = self.status != "missing"
        return ModelSecretEnvFileResult(
            status=self.status,
            secrets=(
                ModelSecretEnvFileReading(
                    name=_NAME, present=present, sha256="0" * 64 if present else None
                ),
            ),
        )


def setup(
    tmp_path: Path, host: ModelOmnidashHostRow, status: Status = "written"
) -> tuple[OmnidashHostInstaller, FakeWriter, list[str]]:
    log: list[str] = []

    def run(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
        argv = list(argv)
        if argv[0] == "loginctl":
            return subprocess.CompletedProcess(argv, 0, "Linger=yes\n", "")
        log.append(" ".join(argv[2:3]))
        out = {"is-active": "active\n", "is-enabled": "enabled\n"}.get(argv[2], "")
        return subprocess.CompletedProcess(argv, 0, out, "")

    node_dir = Path(host.tools_root) / node_archive(host) / "bin"
    node_dir.mkdir(parents=True, exist_ok=True)
    (node_dir / "node").write_text("")
    writer = FakeWriter(log, status)
    installer = OmnidashHostInstaller(
        schedule=load_schedule(),
        overlay=ModelOmnidashHostOverlay(hosts=(host,)),
        home=tmp_path / "home",
        overlay_path=tmp_path / "overlay.yaml",
        run=run,
        fetch=lambda _url: b"",
        user="tester",
        write_secret_env=writer,
    )
    return installer, writer, log


def test_serve_unit_loads_the_secret_env_file(tmp_path: Path) -> None:
    host = secret_row(tmp_path)
    service, _updater, _timer = render_units(
        load_schedule(), host, overlay_path=tmp_path / "o.yaml", home=tmp_path
    )
    assert f"EnvironmentFile={host.secret_env_file}\n" in service
    assert service.index("b.env") < service.index("secret.env")


def test_install_writes_the_secret_env_file_before_it_reloads(tmp_path: Path) -> None:
    host = secret_row(tmp_path)
    installer, writer, log = setup(tmp_path, host)
    result = installer.install("host-a")
    assert result.exit_code == 0, result.stderr
    assert writer.hosts == ["host-a"]
    # nothing else the install writes may land on the secret file
    assert Path(host.secret_env_file).read_text(encoding="utf-8") == (
        f"{_NAME}={writer.value}\n"
    )
    assert log.index("write_env_file") < log.index("daemon-reload")
    assert log.count("restart") == 1
    assert writer.value not in result.stdout + result.stderr


@pytest.mark.parametrize("status", ["refused", "missing", "failed"])
def test_install_stops_before_reload_when_the_write_is_not_written(
    tmp_path: Path, status: Status
) -> None:
    installer, writer, log = setup(tmp_path, secret_row(tmp_path), status)
    result = installer.install("host-a")
    assert result.exit_code == 1
    assert status in result.stderr
    assert _NAME in result.stderr
    assert "daemon-reload" not in log
    assert "restart" not in log
    assert writer.value not in result.stdout + result.stderr


def test_install_of_a_row_without_a_secret_env_file_never_asks_the_store(
    tmp_path: Path,
) -> None:
    installer, writer, log = setup(tmp_path, serve_row(tmp_path))
    result = installer.install("host-a")
    assert result.exit_code == 0, result.stderr
    assert writer.hosts == []
    assert "write_env_file" not in log


def test_unchanged_secret_restarts_nothing_and_a_rotated_one_restarts_once(
    tmp_path: Path,
) -> None:
    installer, writer, log = setup(tmp_path, secret_row(tmp_path))
    assert installer.install("host-a").exit_code == 0
    log.clear()
    second = installer.install("host-a")
    assert second.exit_code == 0
    assert not second.changed
    assert "restart" not in log
    log.clear()
    writer.value = "kc-" + secrets.token_hex(16)
    third = installer.install("host-a")
    assert third.exit_code == 0
    assert third.changed
    assert log.count("restart") == 1


def test_secret_env_fields_belong_to_serve_mode_and_take_an_absolute_path(
    tmp_path: Path,
) -> None:
    host = secret_row(tmp_path)
    assert (host.secret_env_name, host.secret_env_file) == (
        _NAME,
        str(tmp_path / "home" / ".config" / "omnidash" / "secret.env"),
    )
    with pytest.raises(ValueError, match="belong to serve mode only"):
        row(tmp_path, secret_env_file="/abs/secret.env", secret_env_name=_NAME)
    with pytest.raises(ValueError, match="is not an absolute path"):
        secret_row(tmp_path, secret_env_file="relative/secret.env")
    with pytest.raises(ValueError, match="is not a variable name"):
        secret_row(tmp_path, secret_env_name="not a name")
    with pytest.raises(ValueError, match="are set together"):
        secret_row(tmp_path, secret_env_name="")


def test_health_candidate_reads_the_secret_env_file_like_the_unit(
    tmp_path: Path,
) -> None:
    (tmp_path / "a.env").write_text(f"{_NAME}=stale\nOTHER=a\n", encoding="utf-8")
    host = secret_row(
        tmp_path,
        env_files=[str(tmp_path / "a.env")],
        env={"OMNIDASH_DATA_SOURCE": "http"},
    )
    secret_file = Path(host.secret_env_file)
    secret_file.parent.mkdir(parents=True)
    secret_file.write_text(f"{_NAME}=fresh\n", encoding="utf-8")
    _argv, env = serve_candidate(host, load_schedule(), tmp_path / "build")
    assert env[_NAME] == "fresh"
    assert env["OTHER"] == "a"
    assert env["OMNIDASH_DATA_SOURCE"] == "http"


# -- review findings (independent review of this change) ---------------------------------------


@pytest.mark.parametrize(
    "value", ["ab\\cd", '"lead', " padded ", 'quo"te\\', "a\x0bb\x0cc"]
)
def test_health_candidate_reads_exactly_what_the_handler_wrote(
    tmp_path: Path, value: str
) -> None:
    (tmp_path / "a.env").write_text("OTHER=a\n", encoding="utf-8")
    host = secret_row(tmp_path, env_files=[str(tmp_path / "a.env")])
    secret_file = Path(host.secret_env_file)
    secret_file.parent.mkdir(parents=True)
    secret_file.write_bytes(_assignment(_NAME, value))
    _argv, env = serve_candidate(host, load_schedule(), tmp_path / "build")
    assert env[_NAME] == value


def test_a_failed_restart_is_retried_on_the_next_install(tmp_path: Path) -> None:
    host = secret_row(tmp_path)
    installer, _writer, log = setup(tmp_path, host)
    real_run = installer.run
    fail = {"restart": True}

    def run(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
        if list(argv)[2:3] == ["restart"] and fail["restart"]:
            fail["restart"] = False
            log.append("restart-failed")
            return subprocess.CompletedProcess(list(argv), 1, "", "unit failed\n")
        return real_run(argv)

    installer.run = run
    assert installer.install("host-a").exit_code == 1
    log.clear()
    retry = installer.install("host-a")
    assert retry.exit_code == 0, retry.stderr
    assert log.count("restart") == 1
    log.clear()
    assert not installer.install("host-a").changed
    assert "restart" not in log


def test_the_shipped_writer_writes_the_row_through_the_real_handler(
    tmp_path: Path,
) -> None:
    (tmp_path / "home").mkdir(mode=0o700)
    host = secret_row(tmp_path)
    overlay = tmp_path / "overlay.yaml"
    overlay.write_text(
        yaml.safe_dump({"hosts": [host.model_dump(mode="json")]}), encoding="utf-8"
    )
    value = "kc-" + secrets.token_hex(16)
    store = _FakeSecretStore({f"/shared/env/{_NAME}": value})
    write = secret_env_writer(overlay, tmp_path / "home", store_handler=_handler(store))
    result = write(host)
    assert result.status == "written"
    assert (
        Path(host.secret_env_file).read_text(encoding="utf-8") == f"{_NAME}={value}\n"
    )
    assert value not in repr(result)


def test_rows_without_the_fields_never_read_the_secret_store_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        install_module, "SECRET_STORE_CONTRACT", tmp_path / "absent" / "contract.yaml"
    )
    host = serve_row(tmp_path)
    installer, _writer, _log = setup(tmp_path, host)
    plain = OmnidashHostInstaller(
        schedule=installer.schedule,
        overlay=installer.overlay,
        home=installer.home,
        overlay_path=installer.overlay_path,
        run=installer.run,
        fetch=installer.fetch,
        user="tester",
    )
    assert plain.install("host-a").exit_code == 0


def test_secret_env_file_may_not_be_an_env_file_or_the_declared_file(
    tmp_path: Path,
) -> None:
    with pytest.raises(ValueError, match="collides"):
        secret_row(tmp_path, secret_env_file=str(tmp_path / "a.env"))
    declared = f"{tmp_path / 'root'}/omnidash.declared.env"
    with pytest.raises(ValueError, match="collides"):
        secret_row(
            tmp_path, secret_env_file=declared, env={"OMNIDASH_DATA_SOURCE": "http"}
        )


def test_a_directory_at_the_secret_path_is_a_clean_refusal(tmp_path: Path) -> None:
    host = secret_row(tmp_path)
    Path(host.secret_env_file).mkdir(parents=True)
    installer, _writer, log = setup(tmp_path, host, "refused")
    result = installer.install("host-a")
    assert result.exit_code == 1
    assert "refused" in result.stderr
    assert "daemon-reload" not in log
