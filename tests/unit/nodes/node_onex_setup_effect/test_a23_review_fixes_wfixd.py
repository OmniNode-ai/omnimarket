# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""PR #7450 review fixes (worker wfixd). Each test names its defect id.

Customer text never says app, never uses emoji, never shows a provider's, OS's,
sqlite's or Python's own text or a file path; the raw cause goes to the log.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from click.testing import CliRunner

from omnimarket.nodes.node_onex_setup_effect import cli_delegation
from omnimarket.nodes.node_onex_setup_effect.cli_model_table import _Rows

if TYPE_CHECKING:
    from textual.app import ComposeResult
    from textual.events import Click
    from textual.pilot import Pilot
    from textual.screen import Screen

    from omnimarket.nodes.node_onex_setup_effect.cli_tui import OnexTui
    from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_claude import (
        HandlerSetupClaude,
    )
    from omnimarket.nodes.node_onex_setup_effect.models.model_setup_observation import (
        ModelSetupObservation,
    )

pytestmark = pytest.mark.unit

_EMOJI = re.compile("[\U0001f000-\U0001faff☀-➿]")
_RAW = re.compile(
    r"Traceback|Errno|Permission denied|PermissionError|ELOOP|Too many levels|"
    r"sqlite|OperationalError|no such file|ImportError|ModuleNotFound",
    re.IGNORECASE,
)


def _plain(text: str, home: Path) -> None:
    """The customer words carry no raw cause, path, emoji or the word app."""
    assert not _RAW.search(text), text
    assert str(home) not in text, text
    assert not re.search(r"~|\.onex|setup\.lock|\w/\w|\.\w{2,4}\b", text), text
    assert not _EMOJI.search(text), text
    assert not re.search(r"\bapps?\b", text, re.IGNORECASE), text


@pytest.fixture
def fake_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A throwaway HOME: the real ~/.onex, ~/.omninode and ~/.claude are never touched."""
    home = tmp_path / "home"
    home.mkdir()
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(home))
    monkeypatch.setattr(Path, "home", classmethod(lambda _cls: home))
    return home


# --- D1 ---------------------------------------------------------------------


@pytest.mark.parametrize("state", ["off", "on"])
def test_d1_unwritable_onex_home_says_a_plain_sentence(
    fake_home: Path, state: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D1: `onex delegation on|off` with an unwritable ~/.onex is a plain
    sentence with the fix, not a Python traceback."""
    monkeypatch.setattr(cli_delegation, "_has_runnable_model", lambda: True)
    onex = fake_home / ".onex"
    onex.mkdir()
    onex.chmod(0o500)
    try:
        result = CliRunner().invoke(cli_delegation.delegation_group, [state])
    finally:
        onex.chmod(0o700)
    assert not isinstance(result.exception, OSError), repr(result.exception)
    assert result.exit_code == 1, (result.exit_code, result.output)
    _plain(result.output, fake_home)
    assert f"onex delegation {state}" in result.output, result.output


def test_d1_symlinked_setup_lock_says_a_plain_sentence(fake_home: Path) -> None:
    """D1: `setup.lock` a symlink (O_NOFOLLOW gives ELOOP) is a plain sentence."""
    onex = fake_home / ".onex"
    onex.mkdir()
    (fake_home / "elsewhere").write_text("")
    os.symlink(fake_home / "elsewhere", onex / "setup.lock")
    result = CliRunner().invoke(cli_delegation.delegation_group, ["off", "--json"])
    assert not isinstance(result.exception, OSError), repr(result.exception)
    assert result.exit_code == 1, (result.exit_code, result.output)
    body = json.loads(result.output)
    _plain(body["fix"], fake_home)
    assert "onex delegation off" in body["fix"], body


# --- D2 ---------------------------------------------------------------------


def _broken_entry(monkeypatch: pytest.MonkeyPatch, error: Exception) -> None:
    from importlib import metadata
    from types import SimpleNamespace

    def load() -> object:
        raise error

    entry = SimpleNamespace(load=load)
    monkeypatch.setattr(metadata, "entry_points", lambda **_: [entry])


@pytest.mark.parametrize(
    "error",
    [ImportError("no module"), AttributeError("no resolver"), TypeError("bad call")],
)
@pytest.mark.parametrize("verb", ["observe", "apply"])
def test_d2_broken_customer_asset_entry_point_gives_the_fix_sentence(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, error: Exception, verb: str
) -> None:
    """D2: an onex.claude entry point whose module fails to import gives the
    HOOK_ASSETS_UNREADABLE_FIX sentence, not a traceback."""
    from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_claude import (
        HOOK_ASSETS_UNREADABLE_FIX,
        HandlerSetupClaude,
    )
    from omnimarket.nodes.node_onex_setup_effect.models.model_setup_plan import (
        ModelSetupPlan,
    )

    _broken_entry(monkeypatch, error)
    claude = fake_home / ".claude"
    claude.mkdir()
    step = HandlerSetupClaude(name="claude-hooks", claude_home=claude)
    plan = ModelSetupPlan(workspace=fake_home, components=("claude-hooks",))
    result = getattr(step, verb)(plan)
    assert result is not None
    assert result.status == "action_required", result
    assert result.fix == HOOK_ASSETS_UNREADABLE_FIX, result


# --- D3 ---------------------------------------------------------------------

_CUSTOMER = "onex@omninode-tools"
_LEGACY = "onex-delegation@onex-delegation-local"


def _claude_with(
    home: Path, names: tuple[str, ...]
) -> tuple[HandlerSetupClaude, list[tuple[str, ...]]]:
    from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_claude import (
        HandlerSetupClaude,
    )

    claude = home / ".claude"
    (claude / "plugins").mkdir(parents=True)
    rows = {
        name: [{"scope": "user", "installPath": str(home / name)}] for name in names
    }
    (claude / "plugins" / "installed_plugins.json").write_text(
        json.dumps({"version": 2, "plugins": rows})
    )
    binary = home / "claude"
    binary.write_text("")
    ran: list[tuple[str, ...]] = []

    class _Recording(HandlerSetupClaude):
        def _run(self, argv: tuple[str, ...], *, network: bool = False) -> str:
            ran.append(tuple(argv))
            return ""

    return _Recording(claude_home=claude, executable=binary), ran


@pytest.mark.parametrize("enabled", [True, False])
def test_d3_legacy_plugin_does_not_block_the_customer_plugin(
    fake_home: Path, enabled: bool
) -> None:
    """D3: with onex@omninode-tools and the legacy plugin both registered,
    set_enabled changes the customer plugin and never enables the legacy one."""
    step, ran = _claude_with(fake_home, (_CUSTOMER, _LEGACY))
    step.set_enabled(enabled)
    verb = "enable" if enabled else "disable"
    assert any(argv[2:4] == (verb, _CUSTOMER) for argv in ran), ran
    assert not any(argv[2:4] == ("enable", _LEGACY) for argv in ran), ran


def test_d3_legacy_plugin_alone_is_never_enabled(fake_home: Path) -> None:
    """D3: with only the legacy plugin registered, set_enabled(True) never
    enables it (the customer plugin is what has to be installed)."""
    step, ran = _claude_with(fake_home, (_LEGACY,))
    with pytest.raises(ValueError, match="install the selected"):
        step.set_enabled(True)
    assert not any(argv[2:3] == ("enable",) for argv in ran), ran


# --- D4 ---------------------------------------------------------------------


def _developer_status(monkeypatch: pytest.MonkeyPatch, args: list[str]) -> str:
    """`onex delegation status` on a developer install whose recomputed status
    is off (the switch is on, the developer hook is not installed)."""
    from omnimarket.nodes.node_onex_setup_effect.models.model_setup_observation import (
        ModelSetupObservation,
    )
    from omnimarket.nodes.node_onex_setup_effect.models.model_setup_plan import (
        ModelSetupPlan,
    )

    plugin = ModelSetupObservation(
        step="claude-plugin",
        status="success",
        evidence={"skill": "enabled", "customer_hook": "installed"},
    )

    class _Step:
        def __init__(self, *, name: str = "", **_kw: object) -> None:
            self.name = name

        def observe(self, *_a: object, **_kw: object) -> ModelSetupObservation:
            return ModelSetupObservation(
                step="claude-hooks", status="action_required", fix="fixture"
            )

        def outdated_delegation(self) -> bool:
            return False

    monkeypatch.setattr(
        cli_delegation,
        "_plan",
        lambda: ModelSetupPlan(
            workspace=Path("/"), components=("claude-plugin",), developer=True
        ),
    )
    monkeypatch.setattr(cli_delegation, "_observe_skill", lambda *_a, **_k: plugin)
    monkeypatch.setattr(cli_delegation, "HandlerSetupClaude", _Step)
    monkeypatch.setattr(cli_delegation, "delegation_switch_enabled", lambda: True)
    result = CliRunner().invoke(cli_delegation.delegation_group, ["status", *args])
    assert result.exit_code == 0, result.output
    return result.output


def test_d4_developer_status_text_matches_json(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D4: on a developer install whose status is recomputed as off, the text
    says the onex plugin is off, as the JSON does."""
    said = json.loads(_developer_status(monkeypatch, ["--json"]))
    assert said["status"] == "off", said
    text = _developer_status(monkeypatch, [])
    assert "onex plugin  off" in text, text
    assert "onex plugin  on" not in text.replace("onex plugin  off", ""), text
    assert said["plugin"] == "off", said


# --- D5 ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "reason",
    [
        "could not reach 127.0.0.1:8401",
        "server at 192.0.2.10:4290 gave no answer body 4040",  # RFC 5737 documentation address
    ],
)
def test_d5_a_port_is_not_an_http_status(reason: str) -> None:
    """D5: a number inside a port or longer number is not a status code."""
    from omnimarket.nodes.node_onex_setup_effect.cli_model_page import why

    assert why(reason) not in (
        "model_why_key",
        "model_why_credit",
        "model_why_busy",
        "model_why_missing",
    ), reason


@pytest.mark.parametrize(
    ("reason", "word"),
    [
        ("HTTP 401", "model_why_key"),
        ("status 402: out", "model_why_credit"),
        ("error 429.", "model_why_busy"),
        ("(404)", "model_why_missing"),
    ],
)
def test_d5_a_real_status_code_still_reads(reason: str, word: str) -> None:
    """D5: the word-boundary match keeps real codes."""
    from omnimarket.nodes.node_onex_setup_effect.cli_model_page import why

    assert why(reason) == word


# --- D6 ---------------------------------------------------------------------


def test_d6_details_off_the_models_page_never_show_the_provider_text() -> None:
    """D6: `_detail_rows` off the Models page maps status_reason through
    why_word, as the page=True path does."""
    from omnimarket.nodes.node_onex_setup_effect.cli_model_table import _detail_rows
    from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
        tui_design,
    )
    from tests.unit.nodes.node_onex_setup_effect.dplus_support import model_entry

    entry = model_entry("m-1", status="failed").model_copy(
        update={"status_reason": "Incorrect API key provided: sk-abc, HTTP 401"}
    )
    say = tui_design().model_table.details
    for page in (True, False):
        rows = dict(_detail_rows(entry, "OpenRouter", page=page))
        assert "Incorrect" not in rows[say["why"]], (page, rows)
        assert "sk-abc" not in rows[say["why"]], (page, rows)
        assert rows[say["why"]] == tui_design().words["model_why_key"], (page, rows)


# --- D7 ---------------------------------------------------------------------


@pytest.mark.parametrize("tokens", [999_950, 999_999])
def test_d7_metering_tokens_near_a_million_are_not_1000k(tokens: int) -> None:
    """D7: 999950 to 999999 tokens read as 1.0M, never 1000.0k."""
    from omnimarket.nodes.node_onex_setup_effect.metering_page import _compact_tokens

    assert _compact_tokens(tokens) == "1.0M"


def test_d7_metering_tokens_unchanged_elsewhere() -> None:
    """D7: ordinary counts keep their form."""
    from omnimarket.nodes.node_onex_setup_effect.metering_page import _compact_tokens

    assert [_compact_tokens(n) for n in (950, 10_800, 1_200_000, 999_949)] == [
        "950",
        "10.8k",
        "1.2M",
        "999.9k",
    ]


def test_d7_context_of_999600_tokens_is_1m() -> None:
    """D7: the model table's context rounds 999600 tokens to 1M, not 1000K."""
    from omnimarket.nodes.node_onex_setup_effect.cli_model_table import (
        context_text,
        context_words,
    )

    assert context_text(999_600) == "1M"
    assert "1000" not in context_words(999_600)
    assert context_text(999_400) == "999K"


# --- D15 --------------------------------------------------------------------


def test_d15_unreadable_routing_log_is_a_plain_sentence(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """D15: the routing log's sqlite or OS text and path never reach the
    screen; the cause goes to the log."""
    import sqlite3

    from omnimarket.nodes.node_hook_delegate_effect import routing_log

    raw = f"unable to open database file {fake_home}/.onex/evidence.db"

    def broken() -> object:
        raise sqlite3.OperationalError(raw)

    monkeypatch.setattr(routing_log, "routing_counts", broken)
    with caplog.at_level("WARNING"):
        result = CliRunner().invoke(cli_delegation.delegation_group, ["log"])
    assert result.exit_code != 0, result.output
    _plain(result.output, fake_home)
    assert "routing" in result.output.lower(), result.output
    assert raw in caplog.text, caplog.text


# --- D9 ---------------------------------------------------------------------


async def _open_local_window(pilot: Pilot[int], app: OnexTui) -> Screen[object]:
    """Open Local Model's model window: it ends in the add-another-server row."""
    from tests.unit.nodes.node_onex_setup_effect.test_config_more_local_servers import (
        _on,
        _wait,
    )

    await _on(pilot, app, "local")
    await pilot.press("enter")
    await _wait(pilot)
    return app.screen


def _first_column_click(rows: _Rows, key: str | None) -> tuple[int, int]:
    """Where the first column of the row ``key`` is, inside ``rows``: one line
    per entry of ``_y_offsets``, under the one-line header."""
    lines = [k.value for k, _y in rows._y_offsets]
    return (1, 1 + lines.index(key) - int(rows.scroll_offset.y))


@pytest.mark.parametrize("column", ["first", "second"])
async def test_d9_first_column_click_on_add_another_server_opens_it(
    column: str,
) -> None:
    """D9: clicking the first column of `+ Add another server` does what a
    click on its other columns does, not nothing (the second-column case is the
    control: it opens on the current code too, so the click lands on the row)."""
    from omnimarket.nodes.node_onex_setup_effect.cli_tui import KeyScreen
    from tests.unit.nodes.node_onex_setup_effect.test_config_more_local_servers import (
        _app,
        _settle,
    )

    app, _ = _app()
    async with app.run_test(size=(140, 40)) as pilot:
        screen = await _open_local_window(pilot, app)
        rows = screen.query_one("#mt-rows", _Rows)
        assert list(rows.rows)[-1].value == "another-server"
        x, y = _first_column_click(rows, "another-server")
        if column == "second":
            x += rows.columns[next(iter(rows.columns))].get_render_width(rows) + 2
        await pilot.click("#mt-rows", offset=(x, y))
        await _settle(pilot)
        assert isinstance(app.screen, KeyScreen), type(app.screen)


async def test_d9_first_column_click_on_a_group_heading_falls_through(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D9: a group heading's first column is not swallowed: the base table's
    click handler still runs for it."""
    from omnimarket.nodes.node_onex_setup_effect import cli_model_table
    from tests.unit.nodes.node_onex_setup_effect.test_config_more_local_servers import (
        _app,
        _settle,
    )

    seen: list[object] = []
    base = cli_model_table._Rows._on_click

    async def spy(self: _Rows, event: Click) -> None:
        seen.append(event)
        await base(self, event)

    monkeypatch.setattr(cli_model_table._Rows, "_on_click", spy)
    app, _ = _app()
    async with app.run_test(size=(140, 40)) as pilot:
        screen = await _open_local_window(pilot, app)
        rows = screen.query_one("#mt-rows", _Rows)
        heading = next(k.value for k in rows.rows if str(k.value).startswith("group:"))
        x, y = _first_column_click(rows, heading)
        seen.clear()
        await pilot.click("#mt-rows", offset=(x, y))
        await _settle(pilot)
        assert seen, "the click on the group heading never reached the table"


# --- D10 --------------------------------------------------------------------


def test_d10_config_help_does_not_advertise_a_sort_it_cannot_do() -> None:
    """D10: `help.config` names the keys of the screen whose found list keeps
    its order, so it must not advertise `s sort`."""
    from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
        tui_design,
    )

    line = tui_design().model_table.help["config"]
    assert not re.search(r"\bs sort\b", line), line


async def test_d10_s_in_the_found_layout_does_not_claim_a_sort() -> None:
    """D10: `s` where the layout keeps its order changes neither the order nor
    the bar's "sorted by" word."""
    from textual.app import App
    from textual.widgets import DataTable, Static

    from omnimarket.nodes.node_onex_setup_effect.cli_model_table import ModelTable
    from tests.unit.nodes.node_onex_setup_effect.tabs_redesign_support import entry

    class Host(App[None]):
        def compose(self) -> ComposeResult:
            yield ModelTable(selectable=True, layout="found", id="found")

    app = Host()
    async with app.run_test(size=(140, 30)) as pilot:
        table = app.query_one("#found", ModelTable)
        table.set_entries(
            [
                entry("b-model", context=300_000, price_in="0.8", price_out="1.6"),
                entry("a-model", context=131_000, price_in="0.06", price_out="0.24"),
            ]
        )
        for _ in range(3):
            await pilot.pause()
        rows = table.query_one("#mt-rows", DataTable)
        rows.focus()

        def state() -> tuple[list[str], str]:
            bar = str(table.query_one("#mt-bar", Static).render())
            return [str(k.value) for k in rows.rows], bar

        before = state()
        await pilot.press("s")
        for _ in range(3):
            await pilot.pause()
        assert state() == before, (before, state())


# --- D11 --------------------------------------------------------------------

_SIGNED_IN_BY = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "CLAUDE_CODE_OAUTH_TOKEN",
    "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_VERTEX",
    "CLAUDE_CODE_USE_FOUNDRY",
    "CLAUDE_CONFIG_DIR",
)


@pytest.mark.parametrize("name", [n for n in _SIGNED_IN_BY if "USE_" in n])
@pytest.mark.parametrize(
    ("value", "signed_in"),
    [
        ("0", False),
        ("false", False),
        ("no", False),
        (" ", False),
        ("1", True),
        ("true", True),
        ("TRUE", True),
    ],
)
def test_d11_a_cloud_switch_is_signed_in_only_when_true(
    fake_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    value: str,
    signed_in: bool,
) -> None:
    """D11: CLAUDE_CODE_USE_BEDROCK, _VERTEX and _FOUNDRY set to 0 are not a
    sign-in; only a true value is."""
    from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_claude import (
        HandlerSetupClaude,
    )

    for each in _SIGNED_IN_BY:
        monkeypatch.delenv(each, raising=False)
    monkeypatch.setenv(name, value)
    claude = fake_home / ".claude"
    claude.mkdir()
    assert HandlerSetupClaude(claude_home=claude)._recorded_sign_in() is signed_in


def test_d11_a_key_variable_still_counts_when_set(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D11 control: ANTHROPIC_API_KEY set to any value is still a sign-in."""
    from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_claude import (
        HandlerSetupClaude,
    )

    for each in _SIGNED_IN_BY:
        monkeypatch.delenv(each, raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    claude = fake_home / ".claude"
    claude.mkdir()
    assert HandlerSetupClaude(claude_home=claude)._recorded_sign_in() is True


# --- D8 ---------------------------------------------------------------------


def _cli_commands() -> dict[str, set[str] | None]:
    """The onex CLI command list: the `onex.cli` entry points in pyproject plus
    core's own `doctor`; a click group lists its sub-commands, others None."""
    import importlib
    import tomllib

    import click

    root = Path(__file__).resolve().parents[4]
    points = tomllib.loads((root / "pyproject.toml").read_text())["project"][
        "entry-points"
    ]["onex.cli"]
    found: dict[str, set[str] | None] = {"doctor": None}
    for name, target in points.items():
        module, _, attr = target.partition(":")
        command = getattr(importlib.import_module(module), attr, None)
        found[name] = (
            set(command.commands) if isinstance(command, click.Group) else None
        )
    return found


def _named_commands(sentence: str) -> list[tuple[str, str | None]]:
    return [
        (m.group(1), m.group(2))
        for m in re.finditer(
            r"\b(?:[Rr]un|with) onex ([a-z][a-z-]*)(?: ([a-z][a-z-]*))?", sentence
        )
    ]


def _check_actionable(sentence: str | None) -> None:
    assert sentence is not None, "no sentence to name a command"
    from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
        tui_design,
    )

    commands = _cli_commands()
    replaced = {path[0] for path in tui_design().replaced_commands}
    named = _named_commands(sentence)
    assert named, f"names no onex command the customer can run: {sentence!r}"
    for word, sub in named:
        assert word in commands, (word, sentence)
        assert word not in replaced, f"{word} is a replaced command: {sentence!r}"
        group = commands[word]
        if group is not None and sub is not None and sub not in ("again", "to"):
            assert sub in group, (word, sub, sorted(group), sentence)
    assert not _EMOJI.search(sentence), sentence
    assert not re.search(r"\bapps?\b", sentence, re.IGNORECASE), sentence
    assert not _RAW.search(sentence), sentence
    for stale in (
        "repeat this component",
        "repeat onex setup",
        "Remove the unwanted profile",
        "Resolve duplicate",
        "marketplace installer",
        "repair the reported",
    ):
        assert stale.lower() not in sentence.lower(), sentence


def _claude_for_observe(
    home: Path, monkeypatch: pytest.MonkeyPatch, *, signed_in: bool = True
) -> tuple[Path, Path]:
    """A Claude Code that exists, signed in by environment, with a registry dir."""
    for each in _SIGNED_IN_BY:
        monkeypatch.delenv(each, raising=False)
    if signed_in:
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    claude = home / ".claude"
    (claude / "plugins").mkdir(parents=True)
    binary = home / "claude"
    binary.write_text("#!/bin/sh\n")
    binary.chmod(0o755)
    return claude, binary


def _observe(claude: Path, binary: Path, home: Path) -> ModelSetupObservation:
    from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_claude import (
        HandlerSetupClaude,
    )
    from omnimarket.nodes.node_onex_setup_effect.models.model_setup_plan import (
        ModelSetupPlan,
    )

    step = HandlerSetupClaude(claude_home=claude, executable=binary)
    plan = ModelSetupPlan(workspace=home, components=("claude-plugin",))
    return step.observe(plan, read_only=True)


def _register(claude: Path, rows: dict[str, list[dict[str, object]]]) -> None:
    (claude / "plugins" / "installed_plugins.json").write_text(
        json.dumps({"version": 2, "plugins": rows})
    )


def test_d8_cli_command_list_check_is_real() -> None:
    """D8 control: the command check knows real commands and refuses the rest."""
    _check_actionable("Run onex delegation on again, or onex doctor.")
    for bad in (
        "Repeat onex setup --action repair.",
        "Run onex delegation sideways.",
        "Run onex frobnicate.",
        "Repair the reported component.",
    ):
        with pytest.raises(AssertionError):
            _check_actionable(bad)


def test_d8_claude_code_not_installed_names_a_command(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D8: line 246's sentence."""
    claude, _ = _claude_for_observe(fake_home, monkeypatch)
    result = _observe(claude, fake_home / "missing", fake_home)
    _check_actionable(result.fix)


def test_d8_signed_out_names_a_command(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D8: line 686's sentence."""
    claude, binary = _claude_for_observe(fake_home, monkeypatch, signed_in=False)
    result = _observe(claude, binary, fake_home)
    assert result.evidence["claude_code"] == "signed_out"
    _check_actionable(result.fix)


def test_d8_both_profiles_registered_names_a_command(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D8: line 697's sentence."""
    claude, binary = _claude_for_observe(fake_home, monkeypatch)
    _register(
        claude,
        {
            "onex@omninode-tools": [{"scope": "user", "installPath": str(fake_home)}],
            "onex@omninode-tools-dev": [
                {"scope": "user", "installPath": str(fake_home)}
            ],
        },
    )
    result = _observe(claude, binary, fake_home)
    assert result.status == "action_required"
    _check_actionable(result.fix)


def test_d8_duplicate_registrations_name_a_command(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D8: line 707's sentence."""
    claude, binary = _claude_for_observe(fake_home, monkeypatch)
    row = {"scope": "user", "installPath": str(fake_home)}
    _register(claude, {"onex@omninode-tools": [row, dict(row)]})
    result = _observe(claude, binary, fake_home)
    assert result.status == "action_required"
    _check_actionable(result.fix)


def test_d8_stale_manifest_names_a_command(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D8: line 731's sentence."""
    claude, binary = _claude_for_observe(fake_home, monkeypatch)
    folder = fake_home / "installed"
    (folder / ".claude-plugin").mkdir(parents=True)
    (folder / ".claude-plugin" / "plugin.json").write_text(
        json.dumps({"name": "not-onex"})
    )
    _register(
        claude,
        {"onex@omninode-tools": [{"scope": "user", "installPath": str(folder)}]},
    )
    result = _observe(claude, binary, fake_home)
    assert result.status == "unavailable"
    _check_actionable(result.fix)


def test_d8_unreadable_registry_names_a_command(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D8: line 748's sentence."""
    claude, binary = _claude_for_observe(fake_home, monkeypatch)
    (claude / "plugins" / "installed_plugins.json").write_text('{"version": 9}')
    result = _observe(claude, binary, fake_home)
    assert result.status == "failure"
    _check_actionable(result.fix)


def test_d1_an_error_after_the_lock_is_not_called_a_locked_folder(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D1 control: only opening the lock says the folder cannot be written; an
    error from the change itself is left to its own handling."""

    def boom(*_a: object) -> None:
        raise OSError("elsewhere")

    monkeypatch.setattr(cli_delegation, "_change_locked", boom)
    result = CliRunner().invoke(cli_delegation.delegation_group, ["off"])
    assert isinstance(result.exception, OSError), result.output
    assert "cannot be written" not in result.output
