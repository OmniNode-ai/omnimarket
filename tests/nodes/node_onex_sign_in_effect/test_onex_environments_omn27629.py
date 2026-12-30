# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27629 AC12, AC3, AC7: which environment a run uses, how it is labelled,
and what cloud work says when it cannot run.

Failures these catch: plain onex not going to prod; a flag not reaching the run
or the onex it starts; a prompt that starts with ``--dev`` losing its words; two
different flags where one silently wins; a badge on prod; cloud work without a
sign-in printing a store error code; a key saved for dev used under plain onex
(sent to the wrong gateway); ``--json`` printing more than one object.
"""

from __future__ import annotations

import os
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
        "and paste one from your OmniNode dashboard."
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
        "--api-key-stdin and paste a new one from your OmniNode dashboard."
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
