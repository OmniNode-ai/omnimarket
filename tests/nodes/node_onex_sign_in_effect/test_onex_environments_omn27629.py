# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27629 AC12, AC3, AC7: which environment a run uses, how it is labelled,
and what cloud work says when it cannot run.

Failures these catch: plain onex not going to prod; a flag not reaching the run
or the onex it starts; a prompt that starts with ``--dev`` losing its words; two
different flags where one silently wins; a badge on prod; cloud work without a
sign-in printing a store error code; a key saved for dev used under plain onex
(sent to the wrong gateway); ``--json`` printing more than one object.

Amendment 13 A1: an environment saved with ``onex settings`` that shows no label at a
terminal; a flag that loses to the saved choice; a label on prod or on a pipe; a label
that stops the command, or guesses, when the choice cannot be read; a label above the
onex TUI; a saved choice that ends up in ``ONEX_ENV``.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from pathlib import Path

import click
import pytest
from click.testing import CliRunner

from omnimarket.nodes.node_onex_sign_in_effect import launcher
from omnimarket.nodes.node_onex_sign_in_effect.handlers.environment_choice import (
    EnvironmentFlagError,
    badge_for,
    chosen_environment_name,
    take_environment_flags,
)
from omnimarket.nodes.node_onex_sign_in_effect.handlers.handler_environment_label import (
    HandlerEnvironmentLabel,
)
from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_session_store import (
    StoreSignInSession,
)

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name in (
        "ONEX_ENV",
        "ONEX_ENVIRONMENTS_FILE",
        "ONEX_API_BASE_URL",
        "ONEX_API_KEY_FILE",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))


def test_onex_env_flags_prod_default_plain_onex_is_prod() -> None:
    assert chosen_environment_name(None, "prod") == "prod"
    assert take_environment_flags(["cloud", "status"]) == (["cloud", "status"], None)


@pytest.mark.parametrize(
    ("flag", "name"), [("--dev", "dev"), ("--staging", "staging"), ("--prod", "prod")]
)
def test_onex_env_flags_prod_default_flag_picks_the_environment(
    flag: str, name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    rest, chosen = take_environment_flags([flag, "cloud", "status"])
    assert (rest, chosen) == (["cloud", "status"], name)
    monkeypatch.setenv("ONEX_ENV", name)
    # The flag beats a saved `onex settings --environment` choice.
    assert (
        chosen_environment_name("staging" if name != "staging" else "dev", "prod")
        == name
    )


def test_onex_env_flags_prod_default_prompt_words_are_never_taken() -> None:
    rest, chosen = take_environment_flags(["delegate", "--dev", "explain this"])
    assert (rest, chosen) == (["delegate", "--dev", "explain this"], None)


def test_onex_env_flags_prod_default_two_environments_are_refused() -> None:
    with pytest.raises(EnvironmentFlagError):
        take_environment_flags(["--dev", "--staging", "cloud", "status"])
    assert take_environment_flags(["--dev", "--dev"]) == ([], "dev")


def test_onex_env_flags_prod_default_launcher_carries_the_flag_to_child_onex(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[list[str]] = []
    monkeypatch.setattr(launcher, "_gate_applies", lambda: False)
    monkeypatch.setattr(launcher, "hand_over", lambda args: seen.append(list(args)))
    # A person at a terminal sees the label (OMN-27629: never on a pipe).
    monkeypatch.setattr(launcher, "_person_reads_stderr", lambda: True)
    # The launcher writes ONEX_ENV into the process; setting it here makes the undo remove it.
    monkeypatch.setenv("ONEX_ENV", "")
    launcher.main(["--dev", "cloud", "status"])
    assert seen == [["cloud", "status"]]
    assert os.environ["ONEX_ENV"] == "dev"
    assert "[DEV]" in capsys.readouterr().err


def test_onex_env_flags_prod_default_launcher_refuses_two_environments(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(launcher, "hand_over", lambda _args: pytest.fail("ran"))
    with pytest.raises(SystemExit) as stopped:
        launcher.main(["--staging", "--dev", "cloud", "status"])
    assert stopped.value.code == 2
    assert "pick one environment" in capsys.readouterr().err


def test_environment_badge_shown_off_prod() -> None:
    assert badge_for("prod") == ""
    assert badge_for("dev") == "DEV"
    assert badge_for("staging") == "STAGING"


def test_environment_badge_shown_off_prod_never_on_a_plain_prod_cli_line(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(launcher, "_gate_applies", lambda: False)
    monkeypatch.setattr(launcher, "hand_over", lambda _args: None)
    launcher.main(["cloud", "status"])
    launcher.main(["--prod", "cloud", "status"])
    assert "[" not in capsys.readouterr().err


def _saved(environment: str) -> StoreSignInSession:
    """What ``onex settings --environment`` leaves behind."""
    store = StoreSignInSession(onex_home=Path.home() / ".onex")
    store.choose_environment(environment)
    return store


@pytest.fixture
def ran(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """A person at a terminal; the commands that onex went on to run."""
    # The launcher writes ONEX_ENV into the process; setting it here makes the undo remove it.
    monkeypatch.setenv("ONEX_ENV", "")
    seen: list[list[str]] = []
    monkeypatch.setattr(launcher, "_gate_applies", lambda: False)
    monkeypatch.setattr(launcher, "hand_over", lambda args: seen.append(list(args)))
    monkeypatch.setattr(launcher, "_person_reads_stderr", lambda: True)
    return seen


@pytest.mark.parametrize("environment", ["dev", "staging"])
@pytest.mark.parametrize("command", [["cloud", "status"], ["doctor"]])
def test_environment_badge_shown_off_prod_for_a_saved_environment(
    environment: str,
    command: list[str],
    ran: list[list[str]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Every command, not only the cloud ones; and the choice stays out of ONEX_ENV."""
    _saved(environment)
    launcher.main(command)
    said = capsys.readouterr()
    assert said.err.count(f"[{environment.upper()}]") == 1
    assert said.out == ""
    assert ran == [command]
    assert not os.environ.get("ONEX_ENV")


@pytest.mark.parametrize(
    ("saved", "flag", "label"),
    [
        ("staging", "--dev", "[DEV]"),
        ("dev", "--staging", "[STAGING]"),
        ("staging", "--prod", ""),
    ],
)
def test_environment_badge_shown_off_prod_a_flag_wins_over_the_saved_environment(
    saved: str,
    flag: str,
    label: str,
    ran: list[list[str]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    _saved(saved)
    launcher.main([flag, "cloud", "status"])
    said = capsys.readouterr().err
    assert said.count("[") == (1 if label else 0)
    assert label in said
    assert ran == [["cloud", "status"]]


@pytest.mark.parametrize("saved", [None, "prod"])
@pytest.mark.parametrize("flags", [[], ["--prod"]])
def test_environment_badge_shown_off_prod_never_on_prod_at_a_terminal(
    saved: str | None,
    flags: list[str],
    ran: list[list[str]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    if saved:
        _saved(saved)
    launcher.main([*flags, "cloud", "status"])
    assert capsys.readouterr().err == ""
    assert ran == [["cloud", "status"]]


def test_environment_badge_shown_off_prod_never_where_a_program_reads(
    ran: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(launcher, "_person_reads_stderr", lambda: False)
    _saved("staging")
    launcher.main(["cloud", "status", "--json"])
    said = capsys.readouterr()
    assert (said.out, said.err) == ("", "")
    assert ran == [["cloud", "status", "--json"]]


@pytest.mark.parametrize("trouble", ["damaged settings", "no such file", "unknown"])
def test_environment_badge_shown_off_prod_a_choice_that_cannot_be_read_shows_none(
    trouble: str,
    ran: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """No guess and no crash: the command still runs."""
    store = _saved("qa" if trouble == "unknown" else "staging")
    if trouble == "damaged settings":
        store.config_path.write_text("sign_in: [", encoding="utf-8")
    elif trouble == "no such file":
        monkeypatch.setenv("ONEX_ENVIRONMENTS_FILE", str(Path.home() / "gone.yaml"))
    launcher.main(["cloud", "status"])
    assert "[" not in capsys.readouterr().err
    assert ran == [["cloud", "status"]]


@pytest.mark.parametrize(
    ("saved", "chosen", "label"),
    [("staging", "prod", "[STAGING]"), ("prod", "staging", "")],
)
def test_environment_badge_shown_off_prod_a_switch_names_where_it_started(
    saved: str,
    chosen: str,
    label: str,
    ran: list[list[str]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    _saved(saved)
    launcher.main(["settings", "--environment", chosen])
    said = capsys.readouterr().err
    assert label in said
    assert said.count("[") == (1 if label else 0)


@pytest.mark.parametrize("command", [[], ["tui"]])
def test_environment_badge_shown_off_prod_not_above_the_onex_tui(
    command: list[str],
    ran: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The onex TUI shows the environment in its own header."""
    _saved("staging")
    launcher._take_environment(command, HandlerEnvironmentLabel())
    assert capsys.readouterr().err == ""


def _refusal(monkeypatch: pytest.MonkeyPatch, env: str | None) -> str:
    from omnimarket.cli import cli_cloud

    if env:
        monkeypatch.setenv("ONEX_ENV", env)
    with pytest.raises(click.ClickException) as refused:
        cli_cloud._resolve_credential(onex_home=None, base_url=None, api_key_file=None)
    return refused.value.format_message()


def test_cloud_error_lines_plain_no_sign_in_names_the_environment_and_the_fix(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    on_dev = _refusal(monkeypatch, "dev")
    assert on_dev.startswith("DEV needs a cloud key: run")
    assert "onex --dev cloud login" in on_dev
    monkeypatch.delenv("ONEX_ENV")
    on_prod = _refusal(monkeypatch, None)
    assert on_prod.startswith("OmniNode needs a cloud key: run")
    assert "onex cloud login" in on_prod
    assert "--dev" not in on_prod
    for text in (on_dev, on_prod):
        assert "ONEX_CORE" not in text
        assert "[" not in text


@pytest.mark.parametrize(("env", "flag"), [(None, ""), ("dev", " --dev")])
def test_cloud_error_lines_plain_a_missing_cloud_key_says_how_to_add_one(
    env: str | None, flag: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The line for a computer with no cloud key names the command and where the
    key comes from: nothing is left for the person to guess."""
    from omnimarket.cli.cli_cloud import cloud_group

    how = (
        f"run onex{flag} cloud login --api-key-stdin "
        f"and paste one from {_KEY_PAGES[env or 'prod']}."
    )
    assert _refusal(monkeypatch, env).endswith(how)
    result = CliRunner().invoke(cloud_group, ["status"])
    assert result.exit_code != 0
    assert result.output.strip().removeprefix("Error: ").endswith(how)


@pytest.mark.parametrize(
    ("env", "where", "flag"), [(None, "OmniNode", ""), ("dev", "DEV", " --dev")]
)
def test_cloud_error_lines_plain_status_signed_out(
    env: str | None, where: str, flag: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.cli.cli_cloud import cloud_group

    if env:
        monkeypatch.setenv("ONEX_ENV", env)
    result = CliRunner().invoke(cloud_group, ["status"])
    assert result.exit_code != 0
    said = result.output.strip().removeprefix("Error: ")
    assert said.startswith(f"{where} needs a cloud key: run onex{flag} cloud login")
    assert "ONEX_CORE" not in said


class _RefusingGateway:
    """A gateway on a local port that refuses every request as a bad key (HTTP 401),
    with provider-looking text in its body that must never reach the person."""

    def __enter__(self) -> str:
        import json
        import threading
        from http.server import BaseHTTPRequestHandler, HTTPServer

        class Handler(BaseHTTPRequestHandler):
            def _refuse(self) -> None:
                length = int(self.headers.get("content-length") or 0)
                if length:
                    self.rfile.read(length)
                body = json.dumps(
                    {"error": "invalid_api_key", "detail": "SYNTHETIC_PROVIDER_DETAIL"}
                ).encode()
                self.send_response(401)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                self._refuse()

            def do_POST(self) -> None:
                self._refuse()

            def log_message(self, *args: object) -> None:
                return

        self._server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def __exit__(self, *exc: object) -> None:
        self._server.shutdown()
        self._server.server_close()


@pytest.mark.parametrize(
    ("env", "where", "flag"), [(None, "OmniNode", ""), ("dev", "DEV", " --dev")]
)
def test_cloud_error_lines_plain_a_key_the_gateway_refuses_says_how_to_replace_it(
    env: str | None,
    where: str,
    flag: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A wrong key is one plain line naming the environment and the fix: no error
    code, no status number, none of the gateway's own text."""
    from omnimarket.cli.cli_cloud import cloud_group

    if env:
        monkeypatch.setenv("ONEX_ENV", env)
    key_file = tmp_path / "key"
    key_file.write_text("onxk_wrongkey0000")
    key_file.chmod(0o600)
    with _RefusingGateway() as url:
        result = CliRunner().invoke(
            cloud_group,
            [
                "delegate",
                "hello",
                "--task-type",
                "summarization",
                "--base-url",
                url,
                "--api-key-file",
                str(key_file),
            ],
        )
    assert result.exit_code != 0
    said = result.output.strip().removeprefix("Error: ")
    assert said == (
        f"{where} did not accept your cloud key: run onex{flag} cloud login "
        f"--api-key-stdin and paste a new one from {_KEY_PAGES[env or 'prod']}."
    )
    for raw in ("ONEX_CORE", "401", "SYNTHETIC_PROVIDER_DETAIL", "onxk_"):
        assert raw not in said


def _save_key(home: Path, base_url: str) -> None:
    from omnibase_infra.gateway.client.store_gateway_credential import (
        StoreGatewayCredential,
    )

    StoreGatewayCredential(onex_home=home / ".onex").save_api_key(
        tenant_slug="acme", api_key="onxk_testkey", base_url=base_url
    )


def test_cloud_error_lines_plain_a_dev_key_is_never_sent_to_prod(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from omnimarket.cli import cli_cloud

    _save_key(tmp_path, "https://dev.api.omninode.ai")
    text = _refusal(monkeypatch, None)
    assert "saved cloud key is for DEV, not OmniNode" in text
    assert "onex cloud login" in text
    monkeypatch.setenv("ONEX_ENV", "dev")
    from tests.unit.nodes.node_onex_setup_effect.test_tui_cloud_sign_in_omn27629 import (
        _sign_in,
    )

    _sign_in(tmp_path)  # E17: the saved DEV key goes to DEV for a signed-in person
    url, _key = cli_cloud._resolve_credential(
        onex_home=None, base_url=None, api_key_file=None
    )
    assert url == "https://dev.api.omninode.ai"


def test_cloud_error_lines_plain_a_self_hosted_gateway_key_still_works(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from omnimarket.cli import cli_cloud

    _save_key(tmp_path, "https://gateway.example.test")
    url, _key = cli_cloud._resolve_credential(
        onex_home=None, base_url=None, api_key_file=None
    )
    assert url == "https://gateway.example.test"


@pytest.mark.parametrize(
    ("env", "host"), [(None, "api"), ("staging", "staging.api"), ("dev", "dev.api")]
)
def test_onex_env_flags_prod_default_cloud_login_saves_the_environment_gateway(
    env: str | None, host: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from omnibase_infra.gateway.client.store_gateway_credential import (
        StoreGatewayCredential,
    )

    from omnimarket.cli.cli_cloud import cloud_group

    if env:
        monkeypatch.setenv("ONEX_ENV", env)
    result = CliRunner().invoke(
        cloud_group,
        ["login", "--tenant-slug", "acme", "--api-key-stdin"],
        input="onxk_testkey",
    )
    assert result.exit_code == 0, result.output
    saved = StoreGatewayCredential(onex_home=tmp_path / ".onex").load_read_credential()
    assert saved.base_url == f"https://{host}.omninode.ai"


def test_cloud_login_with_a_key_alone_asks_the_gateway_for_the_tenant(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The onex TUI's Set up cloud sends only the key; a key the gateway refuses is
    never saved."""
    from omnibase_core.errors.model_onex_error import ModelOnexError
    from omnibase_infra.gateway.client.store_gateway_credential import (
        StoreGatewayCredential,
    )

    from omnimarket.cli.cli_cloud import cloud_group
    from omnimarket.nodes.node_onex_sign_in_effect.handlers import api_key_sign_in

    asked: list[tuple[str, str]] = []

    def gateway(base_url: str, api_key: str) -> str:
        asked.append((base_url, api_key))
        return "acme"

    monkeypatch.setenv("ONEX_ENV", "dev")
    monkeypatch.setattr(api_key_sign_in, "verify_with_gateway", gateway)
    result = CliRunner().invoke(
        cloud_group, ["login", "--api-key-stdin"], input="onxk_testkey"
    )
    assert result.exit_code == 0, result.output
    assert asked == [("https://dev.api.omninode.ai", "onxk_testkey")]
    saved = StoreGatewayCredential(onex_home=tmp_path / ".onex").load_read_credential()
    assert saved.base_url == "https://dev.api.omninode.ai"

    def refuse(base_url: str, api_key: str) -> str:
        raise ModelOnexError("the gateway refused the key")

    monkeypatch.setattr(api_key_sign_in, "verify_with_gateway", refuse)
    store = tmp_path / ".onex" / "credentials.json"
    before = store.read_bytes()
    result = CliRunner().invoke(
        cloud_group, ["login", "--api-key-stdin"], input="onxk_otherkey"
    )
    assert result.exit_code == 1, result.output
    assert "the gateway refused the key" in result.output
    assert result.exception is None or isinstance(result.exception, SystemExit)
    assert store.read_bytes() == before


@pytest.mark.parametrize(
    ("env", "flag"), [(None, ""), ("dev", " --dev"), ("staging", " --staging")]
)
def test_every_sign_in_line_names_this_runs_environment(
    env: str | None, flag: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Signed out, `onex settings`, `onex logout` and `onex cloud status` each name
    the command for this run's own environment: following a line read on dev must
    never sign anyone in to prod. The cloud line no longer asks for a tenant slug."""
    from omnimarket.cli.cli_cloud import cloud_group
    from omnimarket.handlers.settings.settings_cli import settings_group
    from omnimarket.nodes.node_onex_sign_in_effect.cli import logout_command

    if env:
        monkeypatch.setenv("ONEX_ENV", env)
    settings = CliRunner().invoke(settings_group, [])
    assert settings.output.rstrip().endswith(f"Run onex{flag} login to sign in."), (
        settings.output
    )
    logout = CliRunner().invoke(logout_command, [])
    assert logout.output.rstrip().endswith(f"Run onex{flag} login to sign in."), (
        logout.output
    )
    status = CliRunner().invoke(cloud_group, ["status"])
    assert f"run onex{flag} cloud login --api-key-stdin" in status.output, status.output
    assert "tenant-slug" not in status.output


#: Where each environment's cloud keys are made: its customer app, page API Keys.
_KEY_PAGES = {
    "dev": "https://dev.app.omninode.ai/app/api-keys",
    "staging": "https://staging.app.omninode.ai/app/api-keys",
    "prod": "https://app.omninode.ai/app/api-keys",
}
#: Another environment's gateway, for a saved key that does not fit.
_OTHER_GATEWAYS = {
    "dev": "https://staging.api.omninode.ai",
    "staging": "https://api.omninode.ai",
    "prod": "https://dev.api.omninode.ai",
}


def _no_key_line(env: str, monkeypatch: pytest.MonkeyPatch, home: Path) -> str:
    return _refusal(monkeypatch, env)


def _other_key_line(env: str, monkeypatch: pytest.MonkeyPatch, home: Path) -> str:
    _save_key(home, _OTHER_GATEWAYS[env])
    return _refusal(monkeypatch, env)


def _refused_key_line(env: str, monkeypatch: pytest.MonkeyPatch, home: Path) -> str:
    from omnimarket.cli.cli_cloud import cloud_group

    monkeypatch.setenv("ONEX_ENV", env)
    key_file = home / "key"
    key_file.write_text("onxk_wrongkey0000")
    key_file.chmod(0o600)
    task = ["delegate", "hello", "--task-type", "summarization"]
    with _RefusingGateway() as url:
        result = CliRunner().invoke(
            cloud_group, [*task, "--base-url", url, "--api-key-file", str(key_file)]
        )
    assert result.exit_code != 0
    return result.output


def _key_sign_in_line(
    env: str, gateway: str, monkeypatch: pytest.MonkeyPatch, home: Path
) -> str:
    """What ``onex login --api-key-stdin`` says when ``gateway`` does not take the key."""
    import os

    import yaml

    from omnimarket.nodes.node_onex_sign_in_effect.cli import login_command
    from omnimarket.nodes.node_onex_sign_in_effect.handlers import sign_in_settings
    from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_environments import (
        SHIPPED_ENVIRONMENTS_FILE,
    )

    # The shipped contract, where a key may sign in; this folder's conftest says it may not.
    shipped = Path(sign_in_settings.__file__).parents[1] / "contract.yaml"
    monkeypatch.setattr(sign_in_settings, "CONTRACT_PATH", shipped)
    file = Path(os.environ.get("ONEX_ENVIRONMENTS_FILE") or SHIPPED_ENVIRONMENTS_FILE)
    document = yaml.safe_load(file.read_text())
    document["environments"][env]["gateway"] = gateway
    here = home / "environments-here.yaml"
    here.write_text(yaml.safe_dump(document))
    monkeypatch.setenv("ONEX_ENVIRONMENTS_FILE", str(here))
    monkeypatch.setenv("ONEX_ENV", env)
    result = CliRunner().invoke(
        login_command, ["--api-key-stdin"], input="onxk_wrongkey0000"
    )
    assert result.exit_code != 0
    assert "onxk_wrongkey0000" not in result.output
    return result.output


def _refused_sign_in_line(env: str, monkeypatch: pytest.MonkeyPatch, home: Path) -> str:
    with _RefusingGateway() as url:
        return _key_sign_in_line(env, url, monkeypatch, home)


def _machine_credential_line(
    env: str, monkeypatch: pytest.MonkeyPatch, home: Path
) -> str:
    """The computer holds a machine's credential, not a cloud key."""
    from omnibase_infra.gateway.client.store_gateway_credential import (
        StoreGatewayCredential,
    )

    monkeypatch.setattr(
        StoreGatewayCredential, "load_read_credential", lambda _self: object()
    )
    return _refusal(monkeypatch, env)


def _cloud_on_line(
    why: str,
) -> Callable[[str, pytest.MonkeyPatch, Path], str]:
    def said(env: str, monkeypatch: pytest.MonkeyPatch, home: Path) -> str:
        from omnimarket.nodes.node_onex_setup_effect import cli_cloud_mode
        from omnimarket.nodes.node_onex_setup_effect.cli_delegation import (
            delegation_group,
        )

        monkeypatch.setenv("ONEX_ENV", env)
        monkeypatch.setattr(cli_cloud_mode, "cloud_blocker", lambda: why)
        result = CliRunner().invoke(delegation_group, ["cloud", "on"])
        assert result.exit_code != 0
        return result.output

    return said


def _claude_code_line(
    why: str,
) -> Callable[[str, pytest.MonkeyPatch, Path], str]:
    def said(env: str, monkeypatch: pytest.MonkeyPatch, home: Path) -> str:
        from omnimarket.nodes.node_hook_delegate_effect.handlers import cloud_route
        from omnimarket.nodes.node_onex_setup_effect.cli_cloud_mode import save_cloud

        class _NeverRuns:
            def run(self, args: list[str], timeout_seconds: float) -> object:
                raise AssertionError("nothing may be sent to the cloud")

        monkeypatch.setenv("ONEX_ENV", env)
        save_cloud(True, env)
        monkeypatch.setattr(cloud_route, "cloud_blocker", lambda: why)
        outcome = cloud_route.cloud_first(_NeverRuns(), "Explain this text.", 30)
        assert outcome is not None
        assert outcome.run_here
        return outcome.line

    return said


def _models_cloud_line(why: str) -> Callable[..., str]:
    """What ``onex models cloud`` says for one of its reasons (OMN-28737)."""

    def said(env: str, monkeypatch: pytest.MonkeyPatch, home: Path) -> str:
        from omnimarket.nodes.node_cloud_provider_sync_effect.handlers.handler_cloud_provider_sync import (
            why_words,
        )
        from omnimarket.nodes.node_cloud_provider_sync_effect.models.enum_cloud_sync import (
            EnumCloudSyncWhy,
        )

        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setenv("ONEX_ENV", env)
        return why_words(EnumCloudSyncWhy[why], env)

    return said


#: Every line of the onex CLI and of Claude Code that asks for a cloud key, and its start.
_KEY_LINES = {
    "cli, no key": (_no_key_line, "{where} needs a cloud key: run "),
    "cli, key of another environment": (
        _other_key_line,
        "Your saved cloud key is for ",
    ),
    "cli, key refused": (
        _refused_key_line,
        "{where} did not accept your cloud key: run ",
    ),
    "login, key refused": (
        _refused_sign_in_line,
        "{where} did not accept your cloud key: run ",
    ),
    "cli, a machine's credential": (
        _machine_credential_line,
        "this computer holds a client-credential pair, not the dashboard API key this "
        "command presents. {where} needs a cloud key: run ",
    ),
    "cloud on, no key": (
        _cloud_on_line("cloud_not_set_up"),
        "{where} needs a cloud key: run ",
    ),
    "cloud on, key of another environment": (
        _cloud_on_line("cloud_other_environment"),
        "Your saved cloud key is for ",
    ),
    "claude code, no key": (
        _claude_code_line("cloud_not_set_up"),
        "Cloud is off: {where} needs a cloud key",
    ),
    "claude code, key of another environment": (
        _claude_code_line("cloud_other_environment"),
        "Cloud is off: your saved cloud key is for another environment",
    ),
    "models cloud, no key": (
        _models_cloud_line("NO_CLOUD_KEY"),
        "{cloud} needs a cloud key. Run: ",
    ),
    "models cloud, key of another environment": (
        _models_cloud_line("OTHER_ENVIRONMENT"),
        "Your saved cloud key is not for ",
    ),
    "models cloud, key refused": (
        _models_cloud_line("CLOUD_KEY_REFUSED"),
        "{cloud} did not accept your cloud key. Run: ",
    ),
}


@pytest.mark.parametrize("env", ["dev", "staging", "prod"])
@pytest.mark.parametrize("line", list(_KEY_LINES))
def test_customer_app_key_page_is_named_by_every_line_that_asks_for_a_cloud_key(
    line: str, env: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Amendment 13 C1: the line names the page where that environment's keys are made,
    and keeps the words by which the onex TUI and Claude Code's hook know it."""
    ask, start = _KEY_LINES[line]
    said = ask(env, monkeypatch, tmp_path).strip().removeprefix("Error: ")
    where = {"dev": "DEV", "staging": "STAGING", "prod": "OmniNode"}[env]
    cloud = {"dev": "Cloud dev", "staging": "Cloud staging"}.get(env, "OmniNode Cloud")
    start = start.format(where=where, cloud=cloud)
    assert said.startswith(start)
    assert re.findall(r"https?://[^\s,;]+", said) == [_KEY_PAGES[env] + "."]
    assert "dashboard" not in said.removeprefix(start)


def test_customer_app_key_page_is_named_by_every_reason_of_models_cloud(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A reason that is added later and asks for a cloud key cannot leave out the page."""
    from omnimarket.nodes.node_cloud_provider_sync_effect.models.enum_cloud_sync import (
        EnumCloudSyncWhy,
    )

    asks = {
        why.name: said
        for why in EnumCloudSyncWhy
        if "--api-key-stdin"
        in (said := _models_cloud_line(why.name)("dev", monkeypatch, tmp_path))
    }
    assert set(asks) == {"NO_CLOUD_KEY", "OTHER_ENVIRONMENT", "CLOUD_KEY_REFUSED"}
    assert [name for name, said in asks.items() if _KEY_PAGES["dev"] not in said] == []


@pytest.mark.parametrize("line", list(_KEY_LINES))
def test_customer_app_key_page_is_not_guessed_for_a_file_that_names_none(
    line: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A person's own environments file from before C1 still loads, and no line
    then sends them to a page of ours."""
    own = tmp_path / "environments.yaml"
    own.write_text(
        "default_environment: prod\n"
        "environments:\n"
        "  prod:\n"
        "    issuer: https://auth.example.test/realms/own\n"
        "    client_id: onex-cli\n"
        "    dashboard: https://dash.example.test\n"
        "    gateway: https://api.example.test\n"
        "  other:\n"
        "    issuer: https://auth.example.test/realms/other\n"
        "    client_id: onex-cli\n"
        "    dashboard: https://other.example.test\n"
        f"    gateway: {_OTHER_GATEWAYS['prod']}\n"
    )
    monkeypatch.setenv("ONEX_ENVIRONMENTS_FILE", str(own))
    ask, _start = _KEY_LINES[line]
    said = ask("prod", monkeypatch, tmp_path)
    assert "login --api-key-stdin" in said
    assert "omninode.ai" not in said
    assert "None" not in said
    assert "{" not in said


def test_customer_app_key_page_is_not_named_when_the_gateway_is_not_there(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Nobody refused the key, so the person must not be sent to make a new one."""
    nobody = "http://127.0.0.1:9"
    said = _key_sign_in_line("dev", nobody, monkeypatch, tmp_path)
    assert "sign-in failed" in said
    assert "did not accept your cloud key" not in said
    assert "api-keys" not in said


@pytest.mark.parametrize("env", ["dev", "staging", "prod"])
async def test_customer_app_key_page_is_named_where_the_tui_asks_for_the_key(
    env: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The fifth line of C1: Set up cloud in the onex TUI. The whole address must be
    readable in a small window, because a person types or copies it from there."""
    from textual.widgets import Static

    from omnimarket.nodes.node_onex_setup_effect.cli_tui import CloudSetupScreen
    from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import _app, _Runner

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("ONEX_ENV", env)
    monkeypatch.delenv("ONEX_ENVIRONMENTS_FILE", raising=False)
    runner = _Runner([])
    app = _app(runner)
    async with app.run_test(size=(80, 24)) as pilot:
        app.push_screen(CloudSetupScreen(runner))
        await pilot.pause()
        about = app.screen.query_one("#cs-about", Static)
        said = str(about.render())
        assert re.findall(r"https?://\S+", said) == [_KEY_PAGES[env]]
        assert "dashboard" not in said
        drawn = [
            "".join(piece.text for piece in about.render_line(row))
            for row in range(about.size.height)
        ]
        assert any(_KEY_PAGES[env] in row for row in drawn), drawn  # not cut in two
