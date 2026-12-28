# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-25070 amendment 8 (AC36 to AC40): every onex command needs a sign-in.

The customer launcher (``omnimarket.nodes.node_onex_sign_in_effect.launcher``)
checks the stored sign-in once, before any command runs, and then hands over to
omnibase_core's cli. The tests walk the real command tree, so a command nobody
thought of is refused by default.

Failure modes this module guards (amendment 8):

16. A new command is added and nobody adds it to the check. The walk is over the
    live command tree, and one case registers a dummy command and shows it is
    refused (AC36).
17. An allowed group name lets its whole group through. The allow list holds full
    command paths: ``plugins uninstall`` runs while ``plugins install`` and
    ``plugins`` alone are refused (AC37).
18. A broken or old stored sign-in lets a command through, or crashes with a
    traceback. A corrupt session file, an expired session and missing package
    metadata each refuse with the same sentence, and the TUI fails closed (AC39).
19. The developer route is gated by mistake. The check lives only in the launcher;
    ``omnibase_core.cli.cli_commands`` is not touched (a case reads the script
    line and the group for a callback).
20. A signed-out person is locked out of a fix. update, uninstall, logout,
    doctor, settings and the stop commands run signed out (AC37).

Also: a signed-in person's commands run past the check (AC38), and ``onex secret
register-tenant-key`` with an OpenRouter key and no ``--model`` is refused before
any network call (AC40).

Red on the code before the launcher: the module does not exist, the sign-in rule
returns False when the package metadata is missing, and register-tenant-key sends
the key to the gateway with no model.
"""

from __future__ import annotations

import importlib
import importlib.metadata
import subprocess
import sys
import tomllib
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any

import click
import pytest
import yaml
from click.testing import CliRunner
from omnibase_core.enums.enum_core_error_code import EnumCoreErrorCode
from omnibase_core.errors.model_onex_error import ModelOnexError
from pydantic import SecretStr

from omnimarket.cli import cli_secret
from omnimarket.handlers import model_key_words
from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_sign_in_effect import cli as sign_in_cli
from omnimarket.nodes.node_onex_sign_in_effect.handlers.handler_onex_sign_in import (
    HandlerOnexSignIn,
)
from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_environments import (
    load_sign_in_environments,
)
from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_session_store import (
    StoreSignInSession,
)
from omnimarket.nodes.node_onex_sign_in_effect.models.model_sign_in_session import (
    ModelSignInSession,
)
from tests.unit.nodes.node_onex_setup_effect import tui_parts

#: A name replaced in cli_tui is replaced in every file of the onex TUI (OMN-26620 AC203).
monkeypatch = tui_parts.monkeypatch

pytestmark = pytest.mark.unit

LAUNCHER = "omnimarket.nodes.node_onex_sign_in_effect.launcher"
LINE = "Sign in first: run onex login."
REPO = Path(__file__).resolve().parents[3]

# Written out here, not imported: the test must not agree with the code by sharing it.
ALLOWED: tuple[tuple[str, ...], ...] = (
    # The TUI is the same entry as bare onex: it shows its own sign-in screen.
    ("tui",),
    ("login",),
    ("logout",),
    ("update",),
    ("uninstall",),
    ("plugins", "uninstall"),
    ("plugins", "disable"),
    ("doctor",),
    ("settings",),
    ("stack", "stop"),
    ("dashboard", "stop"),
)


def _launcher() -> ModuleType:
    return importlib.import_module(LAUNCHER)


class HandOver:
    """Stands in for core's cli: records the arguments it was handed, runs nothing."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def __call__(self, args: list[str]) -> None:
        self.calls.append(list(args))


@pytest.fixture(autouse=True)
def _setting_on(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """These cases are the gate itself: turn the contract setting on (OMN-27282; default off)."""
    contract = REPO / "src/omnimarket/nodes/node_onex_sign_in_effect/contract.yaml"
    document = yaml.safe_load(contract.read_text(encoding="utf-8"))
    document["config"]["sign_in"]["require_cloud_sign_in_for_local_commands"] = True
    document["config"]["sign_in"]["require_browser_login"] = (
        True  # OMN-26044: the browser path
    )
    path = tmp_path / "contract_setting_on.yaml"
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    monkeypatch.setattr(
        importlib.import_module(
            "omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_settings"
        ),
        "CONTRACT_PATH",
        path,
    )


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("ONEX_ENVIRONMENTS_FILE", raising=False)
    return tmp_path


@pytest.fixture
def handed(monkeypatch: pytest.MonkeyPatch) -> HandOver:
    recorder = HandOver()
    monkeypatch.setattr(_launcher(), "hand_over", recorder)
    return recorder


def _sign_in(home: Path, *, expires: timedelta = timedelta(hours=1)) -> Path:
    """A stored test sign-in in this temp HOME, the way ``onex login`` stores one."""
    default, environments = load_sign_in_environments()
    env = environments[default]
    StoreSignInSession(onex_home=home / ".onex").save(
        ModelSignInSession(
            environment=env.name,
            issuer=env.issuer,
            client_id=env.client_id,
            email="fixture@example.test",
            subject="fixture-subject",
            token_endpoint=env.issuer + "/protocol/openid-connect/token",
            revocation_endpoint=env.issuer + "/protocol/openid-connect/revoke",
            access_token=SecretStr("fixture-access"),
            refresh_token=SecretStr("fixture-refresh"),
            access_expires_at=datetime.now(UTC) + expires,
        )
    )
    return home / ".onex"


def _run(args: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[int, str]:
    """Run the launcher in this process; its exit code and everything it printed."""
    code = 0
    try:
        _launcher().main(list(args))
    except SystemExit as stop:
        code = stop.code if isinstance(stop.code, int) else 1
    seen = capsys.readouterr()
    return code, seen.out + seen.err


def _tree(group: click.Group) -> Iterator[tuple[str, ...]]:
    """Every command path under the group, groups included, found by walking it."""
    ctx = click.Context(group)
    for name in group.list_commands(ctx):
        command = group.get_command(ctx, name)
        if command is None:
            continue
        yield (name,)
        if isinstance(command, click.Group):
            for rest in _tree(command):
                yield (name, *rest)


def _core_cli() -> click.Group:
    from omnibase_core.cli.cli_commands import cli

    return cli


def _off_the_list() -> list[tuple[str, ...]]:
    return [path for path in _tree(_core_cli()) if path not in ALLOWED]


# -- AC36: signed out, everything off the allow list is refused ----------------


def test_ac36_the_walk_finds_the_real_tree() -> None:
    paths = set(_tree(_core_cli()))
    assert len(paths) > 40, sorted(paths)
    for name in ("delegate", "delegation", "models", "secret", "plugins", "stack"):
        assert (name,) in paths, name


def test_ac36_signed_out_every_command_off_the_list_is_refused(
    home: Path, handed: HandOver, capsys: pytest.CaptureFixture[str]
) -> None:
    refused_wrongly: list[str] = []
    for path in _off_the_list():
        code, shown = _run(list(path), capsys)
        if code == 0 or shown.strip() != LINE or handed.calls:
            refused_wrongly.append(f"{' '.join(path)}: exit {code}, {shown!r}")
        handed.calls.clear()
    assert refused_wrongly == []


def test_ac36_a_new_command_nobody_listed_is_refused(
    home: Path,
    handed: HandOver,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    group = _core_cli()
    ran: list[str] = []

    @click.command("zz-new-command")
    def dummy() -> None:
        ran.append("ran")

    monkeypatch.setitem(group.commands, "zz-new-command", dummy)
    assert group.get_command(click.Context(group), "zz-new-command") is dummy
    code, shown = _run(["zz-new-command"], capsys)
    assert code != 0
    assert shown.strip() == LINE
    assert handed.calls == []
    assert ran == []


def test_ac36_a_signed_out_delegate_stops_in_a_real_process(tmp_path: Path) -> None:
    """The customer launcher as a process, in an empty HOME: nothing else runs.

    The contract setting is on for this case, as in every case of this file.
    """
    setting = importlib.import_module(
        "omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_settings"
    ).CONTRACT_PATH
    program = (
        "import sys, pathlib;"
        "import omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_settings as s;"
        f"s.CONTRACT_PATH = pathlib.Path({str(setting)!r});"
        f"import {LAUNCHER} as m; m.main(['delegate', 'task'])"
    )
    result = subprocess.run(
        [sys.executable, "-c", program],
        capture_output=True,
        text=True,
        timeout=120,
        env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"},
        check=False,
    )
    assert result.returncode != 0
    assert (result.stdout + result.stderr).strip() == LINE


def test_ac36_the_customer_script_points_at_the_launcher() -> None:
    pyproject = tomllib.loads(
        (REPO / "packages" / "omninode-onex" / "pyproject.toml").read_text()
    )
    assert pyproject["project"]["scripts"]["onex"] == f"{LAUNCHER}:main"


def test_ac36_the_developer_route_is_not_gated() -> None:
    """Failure mode 19: core's group carries no sign-in callback of its own."""
    group = _core_cli()
    assert group.callback is None or "sign" not in repr(group.callback).lower()
    assert LAUNCHER not in repr(group.callback)


# -- AC37: signed out, the allow list runs as today ----------------------------


@pytest.mark.parametrize("path", ALLOWED, ids=[" ".join(p) for p in ALLOWED])
def test_ac37_signed_out_an_allowed_path_is_handed_over(
    path: tuple[str, ...],
    home: Path,
    handed: HandOver,
    capsys: pytest.CaptureFixture[str],
) -> None:
    code, shown = _run([*path, "--flag-of-its-own"], capsys)
    assert code == 0
    assert LINE not in shown
    assert handed.calls == [[*path, "--flag-of-its-own"]]


# Amended 2026-12-23 (OMN-26620 AC194): the launcher writes the help page itself.
def test_ac37_signed_out_the_help_page_is_shown(
    home: Path, handed: HandOver, capsys: pytest.CaptureFixture[str]
) -> None:
    code, shown = _run(["--help"], capsys)
    assert code == 0
    assert LINE not in shown
    assert "Everyday commands:" in shown
    assert handed.calls == []


@pytest.mark.parametrize("args", [["--version"], []], ids=str)
def test_ac37_signed_out_version_and_the_bare_command_are_handed_over(
    args: list[str],
    home: Path,
    handed: HandOver,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Bare onex opens the TUI, which shows its own sign-in screen."""
    code, shown = _run(args, capsys)
    assert code == 0
    assert LINE not in shown
    assert handed.calls == [args]


def test_ac37_signed_out_help_on_every_command_is_handed_over(
    home: Path, handed: HandOver, capsys: pytest.CaptureFixture[str]
) -> None:
    for path in _tree(_core_cli()):
        code, shown = _run([*path, "--help"], capsys)
        assert code == 0, path
        assert LINE not in shown, path
    assert len(handed.calls) > 40


def test_ac37_plugins_uninstall_runs_but_the_rest_of_plugins_does_not(
    home: Path, handed: HandOver, capsys: pytest.CaptureFixture[str]
) -> None:
    for refused in (["plugins", "install"], ["plugins"], ["plugins", "list"]):
        code, shown = _run(refused, capsys)
        assert code != 0, refused
        assert shown.strip() == LINE, refused
    code, _ = _run(["plugins", "uninstall"], capsys)
    assert code == 0
    assert handed.calls == [["plugins", "uninstall"]]


@pytest.mark.parametrize(
    "refused",
    [["stack", "start"], ["stack"], ["dashboard", "open"], ["dashboard", "start"]],
    ids=" ".join,
)
def test_ac37_a_group_name_does_not_let_the_whole_group_through(
    refused: list[str],
    home: Path,
    handed: HandOver,
    capsys: pytest.CaptureFixture[str],
) -> None:
    code, shown = _run(refused, capsys)
    assert code != 0
    assert shown.strip() == LINE
    assert handed.calls == []


# -- AC36/AC37, review of amendment 8: click decides what is help and what a command is --


@pytest.mark.parametrize(
    "args",
    [
        ["delegate", "task", "--model", "-h"],
        ["delegate", "task", "--model", "--help"],
        ["delegate", "--model", "-h", "task"],
        ["delegate", "-h"],
        ["models", "-h"],
    ],
    ids=" ".join,
)
def test_ac36_a_help_word_that_is_an_option_value_or_no_help_flag_is_refused(
    args: list[str],
    home: Path,
    handed: HandOver,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """-h is no help flag in this cli, and a value click gives an option is no request."""
    code, shown = _run(args, capsys)
    assert code != 0
    assert shown.strip() == LINE
    assert handed.calls == []


@pytest.mark.parametrize(
    "args",
    [
        ["delegate", "--help"],
        ["delegate", "task", "--help"],
        ["models", "--help"],
        # Amended 2026-12-23 (OMN-26620 AC194): ["--help"] alone is no longer handed
        # over; test_ac37_signed_out_the_help_page_is_shown covers it.
        ["secret", "register-tenant-key", "--help"],
    ],
    ids=" ".join,
)
def test_ac37_a_real_help_request_still_runs_signed_out(
    args: list[str],
    home: Path,
    handed: HandOver,
    capsys: pytest.CaptureFixture[str],
) -> None:
    code, shown = _run(args, capsys)
    assert code == 0
    assert LINE not in shown
    assert handed.calls == [args]


@pytest.mark.parametrize(
    "args",
    [
        ["settings", "--environment", "dev"],
        ["settings", "--json"],
        ["update", "--to", "0.0.3"],
        ["doctor", "--json"],
    ],
    ids=" ".join,
)
def test_ac37_option_values_are_not_read_as_commands_on_the_allow_list(
    args: list[str],
    home: Path,
    handed: HandOver,
    capsys: pytest.CaptureFixture[str],
) -> None:
    code, shown = _run(args, capsys)
    assert code == 0
    assert LINE not in shown
    assert handed.calls == [args]


def test_ac36_an_option_value_before_a_subcommand_does_not_hide_the_command(
    home: Path,
    handed: HandOver,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A group option's value is a value: the command after it is found and refused."""
    group = _core_cli()

    @click.group("zz-group")
    @click.option("--profile")
    def zz_group(profile: str | None) -> None:
        return None

    @zz_group.command("doctor")
    def zz_doctor() -> None:
        return None

    monkeypatch.setitem(group.commands, "zz-group", zz_group)
    code, shown = _run(["zz-group", "--profile", "uninstall", "doctor"], capsys)
    assert code != 0
    assert shown.strip() == LINE
    assert handed.calls == []


def test_ac36_an_option_the_group_does_not_know_is_refused(
    home: Path, handed: HandOver, capsys: pytest.CaptureFixture[str]
) -> None:
    code, shown = _run(["--no-such-option", "delegate", "task"], capsys)
    assert code != 0
    assert shown.strip() == LINE
    assert handed.calls == []


# -- AC38: signed in, the refused commands run past the check -------------------


def test_ac38_signed_in_every_command_runs_past_the_check(
    home: Path, handed: HandOver, capsys: pytest.CaptureFixture[str]
) -> None:
    _sign_in(home)
    paths = _off_the_list()
    assert len(paths) > 30
    for path in paths:
        code, shown = _run([*path, "x"], capsys)
        assert code == 0, path
        assert LINE not in shown, path
    assert len(handed.calls) == len(paths)


def test_ac38_signed_in_delegate_runs_past_the_check(
    home: Path, handed: HandOver, capsys: pytest.CaptureFixture[str]
) -> None:
    _sign_in(home)
    code, shown = _run(["delegate", "task"], capsys)
    assert code == 0
    assert LINE not in shown
    assert handed.calls == [["delegate", "task"]]


# -- AC39: a sign-in that cannot be trusted refuses, with no traceback ----------


def _refuses(capsys: pytest.CaptureFixture[str]) -> None:
    code, shown = _run(["delegate", "task"], capsys)
    assert code != 0
    assert shown.strip() == LINE


def test_ac39_a_missing_package_version_still_refuses_signed_out(
    home: Path,
    handed: HandOver,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def missing(name: str) -> str:
        raise importlib.metadata.PackageNotFoundError(name)

    monkeypatch.setattr(importlib.metadata, "version", missing)
    _refuses(capsys)
    assert handed.calls == []


def test_ac39_an_old_package_version_still_refuses_signed_out(
    home: Path,
    handed: HandOver,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(importlib.metadata, "version", lambda _name: "0.0.1")
    _refuses(capsys)
    assert handed.calls == []


def test_ac39_a_missing_package_version_does_not_stop_a_signed_in_person(
    home: Path,
    handed: HandOver,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _sign_in(home)

    def missing(name: str) -> str:
        raise importlib.metadata.PackageNotFoundError(name)

    monkeypatch.setattr(importlib.metadata, "version", missing)
    code, _ = _run(["delegate", "task"], capsys)
    assert code == 0
    assert handed.calls == [["delegate", "task"]]


def test_ac39_the_sign_in_rule_without_package_metadata_requires_a_sign_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def missing(name: str) -> str:
        raise importlib.metadata.PackageNotFoundError(name)

    monkeypatch.setattr(sign_in_cli.metadata, "version", missing)
    assert sign_in_cli.sign_in_required() is True


@pytest.mark.parametrize(
    "damage",
    ["garbage-config", "tokens-missing", "entry-incomplete"],
)
def test_ac39_a_corrupt_stored_sign_in_refuses(
    damage: str,
    home: Path,
    handed: HandOver,
    capsys: pytest.CaptureFixture[str],
) -> None:
    onex = _sign_in(home)
    if damage == "garbage-config":
        (onex / "config.yaml").write_text("sign_in: [unclosed\n  - : :\n\t}{")
    elif damage == "tokens-missing":
        for leftover in onex.iterdir():
            if leftover.name != "config.yaml" and leftover.is_file():
                leftover.unlink()
    else:
        text = (onex / "config.yaml").read_text()
        (onex / "config.yaml").write_text(text.replace("subject:", "subject_x:"))
    _refuses(capsys)
    assert handed.calls == []


def test_ac39_an_expired_sign_in_the_server_refuses_to_renew_is_refused(
    home: Path,
    handed: HandOver,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _sign_in(home, expires=-timedelta(hours=1))

    def refused(self: HandlerOnexSignIn, session: ModelSignInSession) -> None:
        raise ModelOnexError(
            "refused", error_code=EnumCoreErrorCode.AUTHENTICATION_ERROR
        )

    monkeypatch.setattr(HandlerOnexSignIn, "refresh", refused)
    _refuses(capsys)
    assert handed.calls == []


def test_ac39_the_tui_fails_closed_when_the_sign_in_rule_cannot_be_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(name: str) -> Any:
        raise RuntimeError("the sign-in node is unreadable")

    monkeypatch.setattr(cli_tui, "_lazy", broken)
    assert cli_tui.sign_in_required() is True


def test_ac39_an_unreadable_session_leaves_the_tui_signed_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(name: str) -> Any:
        raise RuntimeError("the sign-in is unreadable")

    monkeypatch.setattr(cli_tui, "_lazy", broken)
    assert cli_tui.signed_in_account() is None
    assert cli_tui.sign_in_required() is True


# -- AC40: an OpenRouter key with no model is refused before the network --------


class _GatewayMustNotBeCalled:
    def __init__(self) -> None:
        self.posts: list[dict[str, Any]] = []

    def post(self, url: str, **kwargs: Any) -> Any:
        self.posts.append(kwargs)
        raise AssertionError("the gateway was called")

    def close(self) -> None:
        return None


def _gateway(
    monkeypatch: pytest.MonkeyPatch, *, terminal: bool
) -> _GatewayMustNotBeCalled:
    fake = _GatewayMustNotBeCalled()
    monkeypatch.setattr(
        cli_secret,
        "_signed_in_gateway",
        lambda: ("https://gateway.test", SecretStr("fixture-key"), fake),
    )
    monkeypatch.setattr(cli_secret, "_stdin_is_tty", lambda: terminal)
    return fake


def _value() -> str:
    return "-".join(["fixture", "key", "value"])


def test_ac40_an_openrouter_key_without_a_model_is_refused_before_the_network(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gateway = _gateway(monkeypatch, terminal=False)
    result = CliRunner().invoke(
        cli_secret.secret_group,
        ["register-tenant-key", "openrouter"],
        input=_value(),
    )
    assert result.exit_code != 0
    assert model_key_words.model_not_chosen_line("openrouter") in result.output
    assert gateway.posts == []


def test_ac40_with_a_model_named_the_key_goes_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gateway = _gateway(monkeypatch, terminal=False)
    CliRunner().invoke(
        cli_secret.secret_group,
        ["register-tenant-key", "openrouter", "--model", "vendor/some-model"],
        input=_value(),
    )
    assert len(gateway.posts) == 1
    assert gateway.posts[0]["json"]["models"] == ["vendor/some-model"]


def test_ac40_at_a_terminal_the_person_is_asked_for_the_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gateway = _gateway(monkeypatch, terminal=True)
    monkeypatch.setattr(cli_secret, "_read_value", lambda _ref: _value())
    monkeypatch.setattr(click, "prompt", lambda *_a, **_k: "vendor/asked-model")
    CliRunner().invoke(cli_secret.secret_group, ["register-tenant-key", "openrouter"])
    assert len(gateway.posts) == 1
    assert gateway.posts[0]["json"]["models"] == ["vendor/asked-model"]


def test_ac40_a_provider_outside_the_catalogue_is_not_asked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gateway = _gateway(monkeypatch, terminal=False)
    CliRunner().invoke(
        cli_secret.secret_group,
        ["register-tenant-key", "groq"],
        input=_value(),
    )
    assert len(gateway.posts) == 1
