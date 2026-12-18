# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26044: nothing in setup or sign-in requires a browser; the node contract says so.

``require_browser_login`` is declared in ``node_onex_sign_in_effect/contract.yaml`` with default false
(operator rulings 2026-12-13T19:34:05Z and 19:44:45Z). False: an OmniNode API key (stdin or the contract's
variable) is a complete sign-in, ``onex login`` never opens a browser, and the launcher, the TUI gate and
``onex cloud login`` take the key. True: the browser path as it was, and a key alone does not pass.
Found by the Hermes canary: ``onex cloud login --api-key-stdin`` exited 1 with "Sign in first: run onex login."
"""

from __future__ import annotations

import importlib
import io
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType

import pytest
import yaml
from click.testing import CliRunner
from omnibase_infra.gateway.client.store_gateway_credential import (
    StoreGatewayCredential,
)
from omnibase_infra.gateway.models.model_gateway_api_key import (
    ModelGatewayApiKeyCredential,
)

from omnimarket.nodes.node_onex_sign_in_effect import cli as sign_in_cli
from omnimarket.nodes.node_onex_sign_in_effect.handlers import api_key_sign_in

pytestmark = pytest.mark.unit

LAUNCHER = "omnimarket.nodes.node_onex_sign_in_effect.launcher"
SETTINGS = "omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_settings"
LINE = "Sign in first: run onex login."
NODE = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_onex_sign_in_effect"
)
CONTRACT = NODE / "contract.yaml"
FLAG = "require_browser_login"
GATE = "require_cloud_sign_in_for_local_commands"
KEY_VAR = "ONEX_API_KEY"
SECRET = "onxk_fixture_not_a_real_key"
TENANT = "fixture-tenant"


@pytest.fixture
def browser_sign_in_world() -> None:
    """Override the directory's autouse fixture: this module tests the world where the flag is false."""


def _launcher() -> ModuleType:
    return importlib.import_module(LAUNCHER)


def _contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **settings: bool
) -> None:
    document = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    document["config"]["sign_in"].update(settings)
    path = tmp_path / "contract_swapped.yaml"
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    monkeypatch.setattr(importlib.import_module(SETTINGS), "CONTRACT_PATH", path)


class HandOver:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def __call__(self, args: list[str]) -> None:
        self.calls.append(list(args))


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    monkeypatch.setenv("HOME", str(home_dir))
    monkeypatch.delenv("ONEX_ENVIRONMENTS_FILE", raising=False)
    monkeypatch.delenv(KEY_VAR, raising=False)
    monkeypatch.setenv("DISPLAY", ":0")
    return home_dir


@pytest.fixture
def handed(monkeypatch: pytest.MonkeyPatch) -> HandOver:
    recorder = HandOver()
    monkeypatch.setattr(_launcher(), "hand_over", recorder)
    return recorder


@pytest.fixture
def no_browser_ever(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    opened: list[str] = []

    def refuse(url: str, *_args: object, **_kwargs: object) -> bool:
        opened.append(url)
        return False

    monkeypatch.setattr(sign_in_cli.webbrowser, "open", refuse)
    yield opened
    assert opened == [], f"a browser was opened: {opened}"


@pytest.fixture
def gateway_names_the_tenant(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    asked: list[tuple[str, str]] = []

    def verify(base_url: str, api_key: str) -> str:
        asked.append((base_url, api_key))
        return TENANT

    monkeypatch.setattr(api_key_sign_in, "verify_with_gateway", verify)
    return asked


def _stop_at_the_browser_decision(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """Record whether login was told not to try a browser, then stop before any sign-in request."""
    taken: list[bool] = []

    def decide(**kw: object) -> bool:
        taken.append(bool(kw["no_browser"]))
        raise RuntimeError("stopped at the browser decision")

    monkeypatch.setattr(sign_in_cli, "browser_can_open", decide)
    return taken


def _run(args: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[int, str]:
    code = 0
    try:
        _launcher().main(list(args))
    except SystemExit as stop:
        code = stop.code if isinstance(stop.code, int) else 1
    seen = capsys.readouterr()
    return code, seen.out + seen.err


def _stored(home: Path) -> ModelGatewayApiKeyCredential:
    credential = StoreGatewayCredential(onex_home=home / ".onex").load_read_credential()
    assert isinstance(credential, ModelGatewayApiKeyCredential)
    return credential


# --- the setting -------------------------------------------------------------


def test_require_browser_login_is_declared_in_the_contract_and_defaults_to_false() -> (
    None
):
    document = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    assert document["config"]["sign_in"][FLAG] is False
    settings = importlib.import_module(SETTINGS)
    assert settings.read_sign_in_settings().require_browser_login is False
    assert settings.browser_login_required() is False


def test_the_contract_flag_is_what_the_code_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _contract(tmp_path, monkeypatch, **{FLAG: True})
    assert importlib.import_module(SETTINGS).browser_login_required() is True


def test_an_unreadable_contract_keeps_the_browser_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        importlib.import_module(SETTINGS), "CONTRACT_PATH", tmp_path / "missing.yaml"
    )
    assert importlib.import_module(SETTINGS).browser_login_required() is True


def test_no_code_literal_decides_the_flag() -> None:
    for path in (
        NODE / "launcher.py",
        NODE / "cli.py",
        NODE / "handlers/api_key_sign_in.py",
        NODE.parents[2] / "omnimarket/cli/cli_cloud.py",
    ):
        source = path.read_text(encoding="utf-8")
        assert f'"{FLAG}"' not in source, path
        assert f"'{FLAG}'" not in source, path


# --- flag false: a key is a complete sign-in ----------------------------------


def test_flag_false_login_signs_in_headless_with_a_key_on_stdin(
    home: Path,
    no_browser_ever: list[str],
    gateway_names_the_tenant: list[tuple[str, str]],
) -> None:
    result = CliRunner().invoke(
        sign_in_cli.login_command,
        ["--api-key-stdin"],
        input=SECRET + "\n",
        catch_exceptions=False,
    )
    assert result.exit_code == 0, result.output
    assert f"tenant '{TENANT}'" in result.output
    assert SECRET not in result.output
    stored = _stored(home)
    assert stored.tenant_slug == TENANT
    assert stored.api_key.get_secret_value() == SECRET
    assert gateway_names_the_tenant[0][1] == SECRET


def test_flag_false_login_signs_in_headless_with_the_key_in_the_environment(
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    no_browser_ever: list[str],
    gateway_names_the_tenant: list[tuple[str, str]],
) -> None:
    monkeypatch.setenv(KEY_VAR, SECRET)
    result = CliRunner().invoke(sign_in_cli.login_command, [], catch_exceptions=False)
    assert result.exit_code == 0, result.output
    assert _stored(home).api_key.get_secret_value() == SECRET


def test_flag_false_a_key_the_gateway_refuses_is_not_stored(
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    no_browser_ever: list[str],
) -> None:
    from omnibase_core.enums.enum_core_error_code import EnumCoreErrorCode
    from omnibase_core.errors.model_onex_error import ModelOnexError

    def refuse(_base: str, _key: str) -> str:
        raise ModelOnexError(
            "the gateway refused the key",
            error_code=EnumCoreErrorCode.AUTHENTICATION_ERROR,
        )

    monkeypatch.setattr(api_key_sign_in, "verify_with_gateway", refuse)
    result = CliRunner().invoke(
        sign_in_cli.login_command, ["--api-key-stdin"], input=SECRET
    )
    assert result.exit_code != 0
    assert SECRET not in result.output
    assert not (home / ".onex" / "credentials.json").exists()


def test_flag_false_an_empty_stdin_says_how_to_pipe_the_key(
    home: Path, no_browser_ever: list[str]
) -> None:
    result = CliRunner().invoke(
        sign_in_cli.login_command, ["--api-key-stdin"], input=""
    )
    assert result.exit_code != 0
    assert "no API key on stdin" in result.output


def test_flag_false_login_with_no_key_still_opens_no_browser(
    home: Path, monkeypatch: pytest.MonkeyPatch, no_browser_ever: list[str]
) -> None:
    """Even on a desktop with a terminal, flag false means the code sign-in, never a browser here."""
    monkeypatch.setattr(sign_in_cli, "_stdin_is_terminal", lambda: True)
    taken = _stop_at_the_browser_decision(monkeypatch)
    result = CliRunner().invoke(sign_in_cli.login_command, [])
    assert taken == [True], result.output


def test_flag_false_the_launcher_passes_a_key_in_the_variable_past_the_gate(
    home: Path,
    handed: HandOver,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _contract(tmp_path, monkeypatch, **{GATE: True})
    code, shown = _run(["delegate", "task"], capsys)
    assert code != 0
    assert shown.strip() == LINE
    monkeypatch.setenv(KEY_VAR, SECRET)
    code, shown = _run(["delegate", "task"], capsys)
    assert code == 0, shown
    assert handed.calls == [["delegate", "task"]]


def test_flag_false_the_launcher_passes_a_stored_key_past_the_gate(
    home: Path,
    handed: HandOver,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _contract(tmp_path, monkeypatch, **{GATE: True})
    StoreGatewayCredential(onex_home=home / ".onex").save_api_key(
        tenant_slug=TENANT, api_key=SECRET, base_url="https://gateway.example.test"
    )
    code, shown = _run(["settings"], capsys)
    assert code == 0, shown
    code, shown = _run(["delegate", "task"], capsys)
    assert code == 0, shown
    assert handed.calls[-1] == ["delegate", "task"]


@pytest.mark.parametrize("args", [["cloud", "login"], ["auth", "login"]])
def test_flag_false_the_key_sign_in_commands_run_while_signed_out(
    args: list[str],
    home: Path,
    handed: HandOver,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The Hermes canary: cloud login --api-key-stdin exited 1 with the sign-in sentence."""
    _contract(tmp_path, monkeypatch, **{GATE: True})
    code, shown = _run([*args, "--api-key-stdin"], capsys)
    assert code == 0, shown
    assert LINE not in shown
    assert handed.calls == [[*args, "--api-key-stdin"]]


def test_flag_false_the_sign_in_gate_of_the_tui_and_dashboard_is_met_by_a_key(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sign_in_cli.metadata, "version", lambda _name: "0.0.4")
    assert sign_in_cli.sign_in_required() is True
    monkeypatch.setenv(KEY_VAR, SECRET)
    assert sign_in_cli.sign_in_required() is False


# --- flag true: the browser path as it was -----------------------------------


@pytest.fixture
def flag_true(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _contract(tmp_path, monkeypatch, **{FLAG: True, GATE: True})


@pytest.mark.usefixtures("flag_true")
def test_flag_true_a_key_alone_does_not_pass_the_launcher(
    home: Path,
    handed: HandOver,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv(KEY_VAR, SECRET)
    code, shown = _run(["delegate", "task"], capsys)
    assert code != 0
    assert shown.strip() == LINE
    assert handed.calls == []


@pytest.mark.usefixtures("flag_true")
def test_flag_true_the_key_sign_in_commands_are_refused_while_signed_out(
    home: Path, handed: HandOver, capsys: pytest.CaptureFixture[str]
) -> None:
    code, shown = _run(["cloud", "login", "--api-key-stdin"], capsys)
    assert code != 0
    assert shown.strip() == LINE


@pytest.mark.usefixtures("flag_true")
def test_flag_true_login_refuses_a_piped_key(
    home: Path, no_browser_ever: list[str]
) -> None:
    result = CliRunner().invoke(
        sign_in_cli.login_command, ["--api-key-stdin"], input=SECRET
    )
    assert result.exit_code != 0
    assert "requires a browser sign-in" in result.output
    assert not (home / ".onex" / "credentials.json").exists()


@pytest.mark.usefixtures("flag_true")
def test_flag_true_login_keeps_the_browser_path_on_a_terminal(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sign_in_cli, "_stdin_is_terminal", lambda: True)
    monkeypatch.setenv(KEY_VAR, SECRET)
    taken = _stop_at_the_browser_decision(monkeypatch)
    CliRunner().invoke(sign_in_cli.login_command, [])
    assert taken == [False]


@pytest.mark.usefixtures("flag_true")
def test_flag_true_login_opens_no_browser_when_stdin_is_not_a_terminal(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sign_in_cli, "_stdin_is_terminal", lambda: False)
    taken = _stop_at_the_browser_decision(monkeypatch)
    CliRunner().invoke(sign_in_cli.login_command, [])
    assert taken == [True]


def test_stdin_that_is_not_a_terminal_is_not_a_terminal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    assert sign_in_cli._stdin_is_terminal() is False
