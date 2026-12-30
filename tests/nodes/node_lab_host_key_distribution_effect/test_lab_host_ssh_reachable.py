# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An out-of-placement row that declares ssh_reachable takes the ssh installs, and its alias is rendered (OMN-27502).

Golden: a row marked ``available: false`` with ``ssh_reachable: true`` receives the declared public keys and host keys, stays out of
placement, and every other lab host carries a managed ``Host`` block for it that resolves to its lab address. Error: an unavailable
row that does not declare ssh_reachable is still skipped by all three installs, an unsafe name or target is refused before any
host is touched, and a table with no ssh_reachable row refuses the alias install.
"""

from __future__ import annotations

import base64
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

from omnimarket.models.lab_host_key import EnumKeyFile, EnumLineState
from omnimarket.models.overlay_keys import ModelLabHostRow, ModelLabHostsTable
from omnimarket.nodes.node_lab_host_key_distribution_effect.handlers.adapter_ssh_host_key_transport import (
    SshHostKeyTransport,
)
from omnimarket.nodes.node_lab_host_key_distribution_effect.handlers.handler_lab_host_declared_host_keys_install import (
    HandlerLabHostDeclaredHostKeysInstall,
    HandlerLabHostSshAliasesInstall,
    render_alias,
)
from omnimarket.nodes.node_lab_host_key_distribution_effect.handlers.handler_lab_host_public_keys_install import (
    HandlerLabHostPublicKeysInstall,
)
from omnimarket.nodes.node_lab_host_key_distribution_effect.models import (
    EnumHostInstallStatus,
    ModelLabHostDeclaredHostKeysInstallRequest,
    ModelLabHostPublicKeysInstallRequest,
    ModelLabHostPublicKeysOverlay,
    ModelLabHostSshAliasesInstallRequest,
)
from omnimarket.nodes.node_lab_host_key_distribution_effect.protocols import (
    HostTransportError,
)
from omnimarket.nodes.node_lab_host_key_distribution_effect.runtime_lab_host_key_distribution import (
    main,
)

pytestmark = pytest.mark.unit


def _key(name: str) -> str:
    return (
        f"ssh-ed25519 {base64.b64encode(f'{name}-declared'.encode()).decode()} {name}"
    )


KEYS = (_key("one"), _key("two"))
HOST_KEY = "ssh-ed25519 AAAAssh0123456789abcdef"


def _table() -> ModelLabHostsTable:
    return ModelLabHostsTable(
        hosts=(
            ModelLabHostRow(name="alpha", target="alpha.example.invalid"),
            ModelLabHostRow(name="beta", target="operator@beta.example.invalid"),
            ModelLabHostRow(
                name="mac",
                target="mac.example.invalid",
                available=False,
                unavailable_reason="inference only",
                ssh_reachable=True,
                ssh_user="serving",
                host_keys=(HOST_KEY,),
            ),
            ModelLabHostRow(
                name="parked",
                target="parked.example.invalid",
                available=False,
                unavailable_reason="parked",
            ),
        )
    )


class FakeTransport:
    """Records each call; one object stands in for all three transports."""

    def __init__(self) -> None:
        self.lines: list[tuple[str, EnumKeyFile, str]] = []
        self.aliases: dict[tuple[str, str], str] = {}
        self.alias_calls: list[tuple[str, str, bool]] = []
        self.refuse: set[str] = set()

    def ensure_line(
        self,
        host: ModelLabHostRow,
        file: EnumKeyFile,
        needle: str,
        line: str,
        *,
        apply: bool,
    ) -> EnumLineState:
        if host.name in self.refuse:
            raise HostTransportError("Permission denied (publickey)")
        if (host.name, file, line) in self.lines:
            return EnumLineState.PRESENT
        if not apply:
            return EnumLineState.ABSENT
        self.lines.append((host.name, file, line))
        return EnumLineState.ADDED

    def ensure_ssh_alias(
        self, host: ModelLabHostRow, name: str, body: str, *, apply: bool
    ) -> EnumLineState:
        self.alias_calls.append((host.name, name, apply))
        if host.name in self.refuse:
            raise HostTransportError("Permission denied (publickey)")
        if self.aliases.get((host.name, name)) == body:
            return EnumLineState.PRESENT
        if not apply:
            return EnumLineState.ABSENT
        self.aliases[(host.name, name)] = body
        return EnumLineState.ADDED


def test_ssh_reachable_defaults_false_and_leaves_placement_alone() -> None:
    row = ModelLabHostRow(name="x", target="x.example.invalid")
    assert row.ssh_reachable is False
    mac = _table().hosts[2]
    assert mac.available is False
    assert mac.model_serving is False
    assert mac.takes_ssh_installs is True
    assert _table().hosts[3].takes_ssh_installs is False
    assert row.takes_ssh_installs is True


def test_declared_keys_reach_an_unavailable_row_that_declares_ssh_reachable() -> None:
    fake = FakeTransport()
    result = HandlerLabHostPublicKeysInstall(fake).handle(
        ModelLabHostPublicKeysInstallRequest(
            table=_table(), keys=ModelLabHostPublicKeysOverlay(keys=KEYS)
        )
    )
    assert result.exit_code == 0
    statuses = {r.host: r.status for r in result.hosts}
    assert statuses == {
        "alpha": EnumHostInstallStatus.OK,
        "beta": EnumHostInstallStatus.OK,
        "mac": EnumHostInstallStatus.OK,
        "parked": EnumHostInstallStatus.SKIPPED,
    }
    assert {host for host, _file, _line in fake.lines} == {"alpha", "beta", "mac"}
    assert [line for host, _f, line in fake.lines if host == "mac"] == list(KEYS)
    again = HandlerLabHostPublicKeysInstall(fake).handle(
        ModelLabHostPublicKeysInstallRequest(
            table=_table(), keys=ModelLabHostPublicKeysOverlay(keys=KEYS)
        )
    )
    assert next(r for r in again.hosts if r.host == "mac").keys_added == 0


def test_declared_keys_dry_run_plans_for_the_unavailable_row_without_writing() -> None:
    fake = FakeTransport()
    result = HandlerLabHostPublicKeysInstall(fake).handle(
        ModelLabHostPublicKeysInstallRequest(
            table=_table(),
            keys=ModelLabHostPublicKeysOverlay(keys=KEYS),
            hosts=("mac", "parked"),
            dry_run=True,
        )
    )
    assert [(r.host, r.status) for r in result.hosts] == [
        ("mac", EnumHostInstallStatus.PLANNED),
        ("parked", EnumHostInstallStatus.SKIPPED),
    ]
    assert fake.lines == []


def test_declared_host_keys_reach_the_ssh_reachable_row_and_still_skip_the_parked_one() -> (
    None
):
    fake = FakeTransport()
    result = HandlerLabHostDeclaredHostKeysInstall(fake).handle(
        ModelLabHostDeclaredHostKeysInstallRequest(table=_table())
    )
    statuses = {r.host: r.status for r in result.hosts}
    assert statuses["parked"] == EnumHostInstallStatus.SKIPPED
    assert statuses["alpha"] == statuses["beta"] == EnumHostInstallStatus.OK
    # The reachable row is the only one that declares a host key, and it takes its own like every other destination.
    assert statuses["mac"] == EnumHostInstallStatus.OK
    line = f"mac,mac.example.invalid {HOST_KEY}"
    assert fake.lines == [
        (host, EnumKeyFile.KNOWN_HOSTS, line) for host in ("alpha", "beta", "mac")
    ]


def test_render_alias_names_the_row_its_address_and_its_login() -> None:
    table = _table()
    assert render_alias(table.hosts[2]) == (
        "Host mac\n  HostName mac.example.invalid\n  User serving"
    )
    # The login of a user@host target applies when the row declares no ssh_user.
    assert render_alias(table.hosts[1]) == (
        "Host beta\n  HostName beta.example.invalid\n  User operator"
    )
    assert (
        render_alias(table.hosts[0]) == "Host alpha\n  HostName alpha.example.invalid"
    )
    jumped = table.hosts[2].model_copy(
        update={"proxy_jump": "jump.example.invalid", "ssh_identity": "~/.ssh/lab_key"}
    )
    assert render_alias(jumped).splitlines()[-2:] == [
        "  ProxyJump jump.example.invalid",
        "  IdentityFile ~/.ssh/lab_key",
    ]


def test_render_alias_refuses_a_name_or_target_ssh_would_read_as_an_option() -> None:
    row = _table().hosts[2]
    with pytest.raises(ValueError, match="plain host name"):
        render_alias(row.model_copy(update={"target": "-oProxyCommand=x"}))
    with pytest.raises(ValueError, match="plain host name"):
        render_alias(row.model_copy(update={"name": "two words"}))


def test_aliases_are_rendered_on_every_other_lab_host_and_never_on_the_row_itself() -> (
    None
):
    fake = FakeTransport()
    handler = HandlerLabHostSshAliasesInstall(fake)
    first = handler.handle(ModelLabHostSshAliasesInstallRequest(table=_table()))
    assert first.exit_code == 0
    assert {r.host: r.status for r in first.hosts} == {
        "alpha": EnumHostInstallStatus.OK,
        "beta": EnumHostInstallStatus.OK,
        "mac": EnumHostInstallStatus.OK,
        "parked": EnumHostInstallStatus.SKIPPED,
    }
    assert set(fake.aliases) == {("alpha", "mac"), ("beta", "mac")}
    assert "HostName mac.example.invalid" in fake.aliases[("alpha", "mac")]
    assert [r.keys_added for r in first.hosts] == [1, 1, 0, 0]
    second = handler.handle(ModelLabHostSshAliasesInstallRequest(table=_table()))
    assert [(r.keys_added, r.keys_present) for r in second.hosts] == [
        (0, 1),
        (0, 1),
        (0, 0),
        (0, 0),
    ]


def test_aliases_dry_run_writes_nothing_and_a_refused_host_does_not_stop_the_rest() -> (
    None
):
    fake = FakeTransport()
    planned = HandlerLabHostSshAliasesInstall(fake).handle(
        ModelLabHostSshAliasesInstallRequest(table=_table(), dry_run=True)
    )
    assert fake.aliases == {}
    assert planned.hosts[0].status == EnumHostInstallStatus.PLANNED
    assert "would-add=1" in planned.lines()[0]
    fake.refuse.add("alpha")
    result = HandlerLabHostSshAliasesInstall(fake).handle(
        ModelLabHostSshAliasesInstallRequest(table=_table())
    )
    assert result.exit_code == 1
    assert {r.host: r.status for r in result.hosts}["beta"] == EnumHostInstallStatus.OK
    assert ("beta", "mac") in fake.aliases


def test_aliases_scope_unknown_host_and_a_table_with_no_reachable_row_refuse() -> None:
    fake = FakeTransport()
    handler = HandlerLabHostSshAliasesInstall(fake)
    scoped = handler.handle(
        ModelLabHostSshAliasesInstallRequest(table=_table(), hosts=("beta",))
    )
    assert [r.host for r in scoped.hosts] == ["beta"]
    unknown = handler.handle(
        ModelLabHostSshAliasesInstallRequest(table=_table(), hosts=("nowhere",))
    )
    assert unknown.exit_code == 2
    assert unknown.refusal is not None
    assert "nowhere" in unknown.refusal
    bare = ModelLabHostsTable(hosts=(_table().hosts[0],))
    none = handler.handle(ModelLabHostSshAliasesInstallRequest(table=bare))
    assert none.exit_code == 2
    assert none.refusal == "no lab host declares ssh_reachable"
    bad = ModelLabHostsTable(
        hosts=(
            _table().hosts[0],
            _table().hosts[2].model_copy(update={"target": "-oProxyCommand=x"}),
        )
    )
    refused = handler.handle(ModelLabHostSshAliasesInstallRequest(table=bad))
    assert refused.exit_code == 2
    assert fake.alias_calls == [("beta", "mac", True)]


def test_cli_declared_ssh_aliases_refuses_without_a_reachable_row_and_exclusive_flags(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bare = tmp_path / "table.yaml"
    bare.write_text(
        ModelLabHostsTable(hosts=(_table().hosts[0],)).model_dump_json(),
        encoding="utf-8",
    )
    assert main(["--declared-ssh-aliases", "--table", str(bare), "--dry-run"]) == 2
    assert "lab-host-ssh-aliases-install refused" in capsys.readouterr().err
    for argv in (
        ["--declared-ssh-aliases", "--declared-keys"],
        ["--declared-ssh-aliases", "--declared-host-keys"],
        ["--declared-ssh-aliases", "--allow-unavailable", "mac"],
        [],
    ):
        with pytest.raises(SystemExit) as exc:
            main(argv)
        assert exc.value.code == 2


needs_ssh = pytest.mark.skipif(
    shutil.which("ssh") is None or shutil.which("bash") is None,
    reason="ssh client and bash needed to read the rendered config back",
)


def _resolved(config: Path, alias: str) -> dict[str, str]:
    done = subprocess.run(
        ["ssh", "-G", "-F", str(config), alias],
        capture_output=True,
        text=True,
        check=True,
    )
    return {
        line.split(" ", 1)[0]: line.split(" ", 1)[1]
        for line in done.stdout.splitlines()
        if " " in line
    }


@needs_ssh
def test_real_script_puts_the_block_first_so_it_wins_over_a_dead_hand_set_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    ssh_dir = home / ".ssh"
    ssh_dir.mkdir(parents=True)
    config = ssh_dir / "config"
    original = (
        "Host mac\n  HostName dead-name.example.invalid\n  User someone\n\n"
        "Host other\n  HostName other.example.invalid\n"
    )
    config.write_text(original, encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    transport = SshHostKeyTransport(local_host="alpha")
    local = ModelLabHostRow(name="alpha", target="alpha.example.invalid", local=True)
    body = render_alias(_table().hosts[2])

    assert _resolved(config, "mac")["hostname"] == "dead-name.example.invalid"
    assert (
        transport.ensure_ssh_alias(local, "mac", body, apply=False)
        == EnumLineState.ABSENT
    )
    assert config.read_text(encoding="utf-8") == original

    assert (
        transport.ensure_ssh_alias(local, "mac", body, apply=True)
        == EnumLineState.ADDED
    )
    resolved = _resolved(config, "mac")
    assert resolved["hostname"] == "mac.example.invalid"
    assert resolved["user"] == "serving"
    assert _resolved(config, "other")["hostname"] == "other.example.invalid"
    assert (ssh_dir / "config.bak-omn27502").read_text(encoding="utf-8") == original
    assert stat.S_IMODE(config.stat().st_mode) == 0o600
    assert list(ssh_dir.glob("config.onex.*")) == []

    after_first = config.read_text(encoding="utf-8")
    assert (
        transport.ensure_ssh_alias(local, "mac", body, apply=True)
        == EnumLineState.PRESENT
    )
    assert config.read_text(encoding="utf-8") == after_first


@needs_ssh
def test_real_script_replaces_a_changed_block_in_place_and_keeps_other_blocks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    config = home / ".ssh" / "config"
    transport = SshHostKeyTransport(local_host="alpha")
    local = ModelLabHostRow(name="alpha", target="alpha.example.invalid", local=True)
    mac = _table().hosts[2]
    # No config yet: the script creates the directory and the file.
    assert (
        transport.ensure_ssh_alias(local, "mac", render_alias(mac), apply=True)
        == EnumLineState.ADDED
    )
    assert (
        transport.ensure_ssh_alias(
            local, "twin", "Host twin\n  HostName twin.example.invalid", apply=True
        )
        == EnumLineState.ADDED
    )
    moved = mac.model_copy(update={"target": "moved.example.invalid"})
    assert (
        transport.ensure_ssh_alias(local, "mac", render_alias(moved), apply=True)
        == EnumLineState.ADDED
    )
    assert (
        transport.ensure_ssh_alias(local, "mac", render_alias(moved), apply=True)
        == EnumLineState.PRESENT
    )
    text = config.read_text(encoding="utf-8")
    assert text.count("# BEGIN onex lab host alias mac") == 1
    assert "mac.example.invalid" not in text
    assert _resolved(config, "mac")["hostname"] == "moved.example.invalid"
    assert _resolved(config, "twin")["hostname"] == "twin.example.invalid"
    assert "\n\n\n" not in text


def test_transport_refuses_an_unsafe_alias_name_or_a_body_holding_a_marker() -> None:
    transport = SshHostKeyTransport(local_host="alpha")
    local = ModelLabHostRow(name="alpha", target="alpha.example.invalid", local=True)
    with pytest.raises(HostTransportError, match="alias name"):
        transport.ensure_ssh_alias(local, "bad name", "Host x", apply=False)
    with pytest.raises(HostTransportError, match="marker"):
        transport.ensure_ssh_alias(
            local, "mac", "Host mac\n# END onex lab host alias mac", apply=False
        )
    with pytest.raises(HostTransportError, match="nonempty"):
        transport.ensure_ssh_alias(local, "mac", "", apply=False)


def test_declared_keys_read_a_named_key_file_instead_of_the_overlay(
    tmp_path: Path,
) -> None:
    keys_file = tmp_path / "keys.yaml"
    keys_file.write_text(
        "keys:\n" + "".join(f'  - "{key}"\n' for key in KEYS), encoding="utf-8"
    )
    table_file = tmp_path / "table.yaml"
    table_file.write_text(_table().model_dump_json(), encoding="utf-8")
    fake = FakeTransport()
    result = HandlerLabHostPublicKeysInstall(fake).handle(
        ModelLabHostPublicKeysInstallRequest(
            table_path=str(table_file), keys_path=str(keys_file), hosts=("mac",)
        )
    )
    assert result.exit_code == 0
    assert [line for _host, _file, line in fake.lines] == list(KEYS)
    missing = HandlerLabHostPublicKeysInstall(fake).handle(
        ModelLabHostPublicKeysInstallRequest(
            table_path=str(table_file), keys_path=str(tmp_path / "none.yaml")
        )
    )
    assert missing.exit_code == 2
    with pytest.raises(SystemExit) as exc:
        main(["--declared-ssh-aliases", "--keys", str(keys_file)])
    assert exc.value.code == 2


def test_the_host_row_model_refuses_an_unknown_column() -> None:
    """The settings that name ssh_reachable merge after this model is on the dev branch: before it, the row is refused whole."""
    with pytest.raises(ValueError, match="not_a_column"):
        ModelLabHostRow.model_validate(
            {"name": "x", "target": "x.example.invalid", "not_a_column": True}
        )
