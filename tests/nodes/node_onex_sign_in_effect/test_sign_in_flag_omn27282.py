# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27282: local commands need no cloud sign-in unless the node contract says so.

The setting ``require_cloud_sign_in_for_local_commands`` is declared in
``node_onex_sign_in_effect/contract.yaml`` with default false. Off, the launcher
hands every command over with no person session; on, it refuses with the existing
sentence. ``onex cloud delegate`` takes a machine credential (the stored gateway
credential of ``onex auth login``) or an API key in the one environment variable the
contract names, and with neither refuses with a typed reason naming both.
"""

from __future__ import annotations

import importlib
from pathlib import Path
from types import ModuleType

import click
import pytest
import yaml
from omnibase_infra.gateway.client.store_gateway_credential import (
    StoreGatewayCredential,
)

pytestmark = pytest.mark.unit

LAUNCHER = "omnimarket.nodes.node_onex_sign_in_effect.launcher"
SETTINGS = "omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_settings"
LINE = "Sign in first: run onex login."
NODE = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_onex_sign_in_effect"
)
CONTRACT = NODE / "contract.yaml"
SETTING = "require_cloud_sign_in_for_local_commands"
KEY_VAR = "ONEX_API_KEY"
SECRET = "onxk_fixture_not_a_real_key"


def _launcher() -> ModuleType:
    return importlib.import_module(LAUNCHER)


class HandOver:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def __call__(self, args: list[str]) -> None:
        self.calls.append(list(args))


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("ONEX_ENVIRONMENTS_FILE", raising=False)
    monkeypatch.delenv(KEY_VAR, raising=False)
    return tmp_path


@pytest.fixture
def handed(monkeypatch: pytest.MonkeyPatch) -> HandOver:
    recorder = HandOver()
    monkeypatch.setattr(_launcher(), "hand_over", recorder)
    return recorder


@pytest.fixture
def setting_on(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The node contract with the setting turned on, swapped in as the contract read."""
    document = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    document["config"]["sign_in"][SETTING] = True
    path = tmp_path / "contract_on.yaml"
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    monkeypatch.setattr(importlib.import_module(SETTINGS), "CONTRACT_PATH", path)


def _run(args: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[int, str]:
    code = 0
    try:
        _launcher().main(list(args))
    except SystemExit as stop:
        code = stop.code if isinstance(stop.code, int) else 1
    seen = capsys.readouterr()
    return code, seen.out + seen.err


LOCAL = [["delegate", "task"], ["doctor"], ["settings"]]


@pytest.mark.parametrize("args", LOCAL, ids=lambda a: a[0])
def test_local_command_runs_without_cloud_sign_in(
    args: list[str],
    home: Path,
    handed: HandOver,
    capsys: pytest.CaptureFixture[str],
) -> None:
    code, shown = _run(args, capsys)
    assert code == 0, shown
    assert LINE not in shown
    assert handed.calls == [args]


@pytest.mark.usefixtures("setting_on")
def test_local_command_requires_sign_in_when_setting_on(
    home: Path, handed: HandOver, capsys: pytest.CaptureFixture[str]
) -> None:
    code, shown = _run(["delegate", "task"], capsys)
    assert code != 0
    assert shown.strip() == LINE
    assert handed.calls == []


def _store_key(home: Path) -> None:
    StoreGatewayCredential(onex_home=home / ".onex").save_api_key(
        tenant_slug="fixture", api_key=SECRET, base_url="https://dev.example.test"
    )


def test_delegate_accepts_machine_credential_stored_by_auth_login(
    home: Path,
) -> None:
    from omnimarket.cli import cli_cloud

    _store_key(home)
    base_url, key = cli_cloud._resolve_credential(
        onex_home=None, base_url=None, api_key_file=None
    )
    assert base_url == "https://dev.example.test"
    assert key.get_secret_value() == SECRET


def test_delegate_accepts_machine_credential_api_key_in_the_documented_variable(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.cli import cli_cloud

    monkeypatch.setenv(KEY_VAR, SECRET)
    base_url, key = cli_cloud._resolve_credential(
        onex_home=None, base_url="https://dev.example.test", api_key_file=None
    )
    assert base_url == "https://dev.example.test"
    assert key.get_secret_value() == SECRET


def test_delegate_accepts_machine_credential_refuses_with_neither_naming_both(
    home: Path,
) -> None:
    from omnimarket.cli import cli_cloud

    with pytest.raises(click.ClickException) as refused:
        cli_cloud._resolve_credential(
            onex_home=None, base_url="https://dev.example.test", api_key_file=None
        )
    assert getattr(refused.value, "reason", None) == "no_machine_credential"
    text = refused.value.format_message()
    assert "onex auth login" in text
    assert KEY_VAR in text


@pytest.mark.usefixtures("setting_on")
def test_delegate_accepts_machine_credential_past_the_gate_when_setting_on(
    home: Path,
    handed: HandOver,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    args = ["cloud", "delegate", "task"]
    code, shown = _run(args, capsys)
    assert code != 0
    assert shown.strip() == LINE
    monkeypatch.setenv(KEY_VAR, SECRET)
    code, shown = _run(args, capsys)
    assert code == 0, shown
    assert handed.calls == [args]


def test_sign_in_setting_declared_in_contract() -> None:
    document = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    block = document["config"]["sign_in"]
    assert block[SETTING] is False
    assert block["cloud_delegate_api_key_env_var"] == KEY_VAR
    settings = importlib.import_module(SETTINGS).read_sign_in_settings()
    assert settings.require_cloud_sign_in_for_local_commands is False
    assert settings.cloud_delegate_api_key_env_var == KEY_VAR


@pytest.mark.usefixtures("setting_on")
def test_sign_in_setting_declared_in_contract_is_what_the_launcher_reads() -> None:
    settings = importlib.import_module(SETTINGS).read_sign_in_settings()
    assert settings.require_cloud_sign_in_for_local_commands is True


def test_sign_in_setting_declared_in_contract_has_no_code_literal() -> None:
    for path in (NODE / "launcher.py", NODE.parents[2] / "omnimarket/cli/cli_cloud.py"):
        source = path.read_text(encoding="utf-8")
        for name in (SETTING, KEY_VAR):
            assert f'"{name}"' not in source, path
            assert f"'{name}'" not in source, path
