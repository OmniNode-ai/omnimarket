# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The onex terminal UI (OMN-23413 Amendments 2 and 3), driven headless.

Failure modes:
  F1. The `/` palette lists more or fewer commands than
      ``tui_design.yaml``'s ``customer_commands`` declares (AC17).
  F2. A palette command runs something other than the CLI command it names.
  F3. Free text is not delegated, or its answer, model, cost and run id are lost
      (AC18).
  F4. A command or delegation that fails crashes the app or hides the reason.
  F5. A command that prompts (consent, hidden key, interactive setup) is run
      inside the output pane, where it can never be answered.
  F6. Esc does not close the palette, or quitting needs more than one key.
  F7. /config asks for a typed model id, or shows a list without context,
      price, capabilities and status, or loses ticks the user made (AC22).
  F8. /delegation asks for a URL, model or credential, or turns Claude Code
      delegation on with no selected model (AC25, AC26).
  F9. /model shows a different list or different words than /config, or an
      unknown price reads as free (AC20, AC27).
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable
from pathlib import Path

import click
import pytest
from textual.pilot import Pilot

from omnimarket.handlers.routing.provider_feature_flags import provider_turned_off
from omnimarket.nodes.node_onex_setup_effect.cli_tui import (
    ModelTuiStatus,
    OnexTui,
    command_tree,
)
from omnimarket.nodes.node_onex_setup_effect.handlers.setup_contract_values import (
    loopback_url,
)

pytestmark = pytest.mark.unit

#: models.dev as the fixture states it: no test reaches the network.
_MODELS_DEV = {
    ("openrouter", "qwen/qwen3.8-27b"): {
        "name": "Qwen3.8 27B",
        "tool_call": True,
        "reasoning": True,
        "attachment": False,
        "modalities": {"input": ["text", "image"]},
        "limit": {"context": 262144, "output": 32768},
        "cost": {"input": 0.2, "output": 0.8, "cache_read": 0.02},
    },
}


def _index():
    from omnimarket.handlers.model_catalog import ModelsDevIndex

    return ModelsDevIndex(
        models=_MODELS_DEV,
        fetched_at="2026-11-12T00:00:00+00:00",
        stale=False,
        error=None,
    )


@pytest.fixture(autouse=True)
def _no_network_index(monkeypatch: pytest.MonkeyPatch) -> None:
    from omnimarket.nodes.node_onex_setup_effect import cli_tui

    monkeypatch.setattr(cli_tui, "_default_index", _index)
    monkeypatch.setattr(cli_tui, "_default_read_server", lambda _base, _models: {})


def _found(app: OnexTui):
    from omnimarket.nodes.node_onex_setup_effect.cli_model_table import ModelTable

    return app.screen.query_one("#found", ModelTable)


def _tick(app: OnexTui, *model_ids: str) -> None:
    """Tick rows by id, in the order given (the order delegation tries them)."""
    from omnimarket.nodes.node_onex_setup_effect.cli_model_table import entry_key

    table = _found(app)
    by_id = {entry.model_id: entry for entry in table.entries}
    table.set_ticked(
        [
            *(entry_key(e) for e in table.ticked),
            *(entry_key(by_id[m]) for m in model_ids),
        ]
    )


#: Ceiling for a listing that is still running after the fixed pause.
_FIND_DEADLINE_SECONDS = 60.0


def _find_running(app: OnexTui) -> bool:
    """True while the model-list worker ("find" group) has not finished."""
    return any(
        worker.group == "find" and not worker.is_finished for worker in app.workers
    )


async def _wait_for_models[T](pilot: Pilot[T]) -> None:
    """The list loads on its own once the key or URL stops changing."""
    from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
        tui_design,
    )

    await pilot.pause(tui_design().auto_find_seconds + 0.4)
    await pilot.pause()
    # The fixed pause starts the listing; it does not finish it. On a loaded
    # runner the worker thread ends later, so wait on the worker itself.
    deadline = time.monotonic() + _FIND_DEADLINE_SECONDS
    while _find_running(pilot.app) and time.monotonic() < deadline:
        await pilot.pause(0.05)
    await pilot.pause()


async def _wait_for_row[T](pilot: Pilot[T], app: OnexTui, model_id: str) -> None:
    """Wait until the list shows ``model_id``; a loaded runner can outlast the fixed pause."""
    for _ in range(50):
        if any(e.model_id == model_id for e in _found(app).entries):
            return
        await pilot.pause(0.2)


_OLLAMA_DEFAULT = loopback_url(11434)


@click.group()
def _root() -> None:
    """Fixture root."""


@_root.group("models")
def _models() -> None:
    """Model servers."""


@_models.command("connections")
def _connections() -> None:
    """List named model connections."""


@_models.command("connect")
@click.option("--yes", is_flag=True)
def _connect(yes: bool) -> None:
    """Connect a model server."""


@_root.command("doctor")
def _doctor() -> None:
    """Check this install."""


@_root.command("metering")
@click.option("--key", prompt=True)
def _metering(key: str) -> None:
    """Show metering (prompts, so it runs in the real terminal)."""


@_root.command("setup")
@click.option("--interactive/--no-interactive", default=True)
def _setup(interactive: bool) -> None:
    """Set up ONEX on this machine."""


def test_command_tree_lists_every_leaf_with_help_and_terminal_need() -> None:
    """F1, F5."""
    tree = {entry.path: entry for entry in command_tree(_root)}
    assert set(tree) == {
        ("models", "connections"),
        ("models", "connect"),
        ("doctor",),
        ("metering",),
        ("setup",),
    }
    assert tree[("metering",)].needs_terminal
    assert tree[("models", "connections")].help == "List named model connections."
    assert not tree[("models", "connections")].needs_terminal
    assert tree[("models", "connect")].needs_terminal
    assert tree[("setup",)].needs_terminal


def test_command_tree_picks_up_a_command_added_later() -> None:
    """F1: nothing is hard-coded; a newly registered command appears."""

    @_models.command("benchmark")
    def _benchmark() -> None:
        """Time each model."""

    try:
        assert ("models", "benchmark") in {e.path for e in command_tree(_root)}
    finally:
        _models.commands.pop("benchmark")


def test_command_tree_of_the_real_onex_has_the_setup_and_models_commands() -> None:
    from omnibase_core.cli.cli_commands import cli

    paths = {entry.path for entry in command_tree(cli)}
    for expected in (
        ("setup",),
        ("delegate",),
        ("models", "connect"),
        ("tui",),
    ):
        assert expected in paths, expected


#: The setup read the TUI starts with (OMN-23413), which tests of a command leave out.
_SETUP_READS = {("models", "list", "--json"), ("models", "connections", "--json")}


def _commands(runner: _Runner) -> list[tuple[str, ...]]:
    """The runner's calls without the start-up setup read."""
    return [c for c in runner.calls if c not in _SETUP_READS]


async def stack_cli(argv: tuple[str, ...]) -> tuple[int, str, str]:
    """`onex stack ...` run for real, in-process (OMN-26620 amendment 24, AC161).

    The /docker keys run onex stack commands, so a test that fakes compose
    (cli_stack.run_compose, a docker on PATH) still reaches compose through
    the command the onex CLI runs. Whether Docker answers is not these tests'
    subject (test_stack_commands_omn26620_a24 owns it), so it answers here. A
    thread, because the command runs its own event loop."""
    from unittest import mock

    from click.testing import CliRunner

    from omnimarket.nodes.node_onex_setup_effect import cli_stack

    def invoke() -> tuple[int, str, str]:
        with mock.patch.object(cli_stack, "ensure_docker", return_value=None):
            result = CliRunner().invoke(cli_stack.stack_group, list(argv[1:]))
        return result.exit_code, result.stdout, ""

    return await asyncio.to_thread(invoke)


class _Runner:
    def __init__(
        self,
        lines: list[str],
        code: int = 0,
        captured: str = "",
        errors: str = "",
        by_command: dict[tuple[str, ...], str] | None = None,
    ) -> None:
        self.calls: list[tuple[str, ...]] = []
        self.stdins: list[str | None] = []
        self._by_command = by_command or {}
        self.terminal_calls: list[tuple[str, ...]] = []
        self._lines = lines
        self._code = code
        self._captured = captured
        self._errors = errors

    async def capture(
        self, argv: tuple[str, ...], stdin: str | None = None
    ) -> tuple[int, str, str]:
        self.calls.append(argv)
        self.stdins.append(stdin)
        if argv[:2] == ("stack", "start") and argv[:2] not in self._by_command:
            return await stack_cli(argv)
        return self._code, self._by_command.get(argv[:2], self._captured), self._errors

    async def stream(
        self,
        argv: tuple[str, ...],
        emit: Callable[[str], None],
        stdin: str | None = None,
    ) -> int:
        self.calls.append(argv)
        self.stdins.append(stdin)
        # As the real runner: a command's own output, then stderr merged in.
        text = self._by_command.get(argv[:2])
        for line in self._lines if text is None else text.splitlines():
            emit(line)
        for line in self._errors.splitlines():
            if line.strip():
                emit(line)
        return self._code

    def in_terminal(self, argv: tuple[str, ...]) -> int:
        self.terminal_calls.append(argv)
        return 0


class _SetupFailureRunner(_Runner):
    # AC86 requires a successful selection read before the failing setup step.
    async def capture(
        self, argv: tuple[str, ...], stdin: str | None = None
    ) -> tuple[int, str, str]:
        code, output, error = await super().capture(argv, stdin)
        if argv[:2] in (("models", "list"), ("models", "connections")):
            return 0, output, ""
        return code, output, error


async def _status() -> ModelTuiStatus:
    return ModelTuiStatus(model="Qwen3.8-27B", delegation="off")


def _app(runner: _Runner) -> OnexTui:
    return OnexTui(root=_root, runner=runner, load_status=_status)


_READS = {
    ("models", "list"),
    ("models", "connections"),
    ("dashboard", "status"),  # the sidebar's state words (OMN-26620 AC22)
    ("stack", "status"),
}


def _actions(runner: _Runner) -> list[tuple[str, ...]]:
    """The commands a test's actions ran, without the reads a tab reloads with."""
    return [call for call in runner.calls if call[:2] not in _READS]


def _log_text(app: OnexTui) -> str:
    """What the user can read: the main log and, while a tab is open, its note
    line, where a tab's action shows how it went (OMN-23413)."""
    main = app.screen_stack[0]
    lines = [str(line) for line in main.query_one("#output").lines]
    for note in ("#note", "#dnote", "#pnote"):
        lines += [str(w.render()) for w in app.screen.query(note)]
    return "\n".join(lines)


async def test_slash_opens_a_filtered_palette_and_escape_closes_it() -> None:
    """F1, F6."""
    app = _app(_Runner([]))
    async with app.run_test() as pilot:
        await pilot.press("slash", "d", "o", "c", "t")
        palette = app.query_one("#palette")
        assert palette.display
        shown = [str(option.prompt) for option in palette.options]
        assert [next(w for w in t.split() if w.startswith("/")) for t in shown] == [
            "/doctor"
        ]
        assert not any("/setup" in text for text in shown)
        await pilot.press("escape")
        assert not palette.display


async def test_enter_runs_the_named_cli_command_and_shows_its_output() -> None:
    """F2."""
    runner = _Runner(["openrouter  ready  qwen/qwen3.8-27b"])
    app = _app(runner)
    async with app.run_test() as pilot:
        for key in "/doctor":
            await pilot.press("space" if key == " " else "slash" if key == "/" else key)
        await pilot.press("enter")
        await pilot.pause()
        assert _commands(runner) == [("doctor",)]
        assert "qwen/qwen3.8-27b" in _log_text(app)


_SETUP_REPORT = json.dumps(
    {
        "observations": [
            {
                "step": "preflight",
                "status": "success",
                "changed": False,
                "evidence": {},
            },
            {
                "step": "workspace",
                "status": "success",
                "changed": True,
                "evidence": {"workspace": "/tmp/ws"},
            },
            {
                "step": "models",
                "status": "success",
                "changed": True,
                "evidence": {"local": "llama3.2; backend=local-url; tested_at=now"},
            },
        ]
    },
    indent=2,
)


_DELEGATED = json.dumps(
    {
        "status": "success",
        "run_id": "175dde92-4151-4d52-ac68-aca5e4042afd",
        "result": {
            "status": "completed",
            "model_name": "Qwen3.8-27B",
            "response": "A receipt proves the run happened.",
            "metrics": {
                "total_tokens": 2257,
                "latency_ms": 6724,
                "cost_usd": 0.0,
                "cost_savings_usd": 0.010386,
            },
        },
    }
)


async def test_plain_text_is_delegated_and_its_receipt_reaches_the_status_bar() -> None:
    """F3: the answer, model, tokens, time, cost, saving and run id are shown."""
    runner = _Runner([], captured="diagnostic line\n" + _DELEGATED + "\n")
    app = _app(runner)
    async with app.run_test() as pilot:
        for key in "hello":
            await pilot.press(key)
        await pilot.press("enter")
        await pilot.pause()
        assert _commands(runner) == [("delegate", "hello", "--json")]
        text = _log_text(app)
        assert "A receipt proves the run happened." in text
        assert "Qwen3.8-27B" in text
        assert "2.3k tokens" in text
        assert "6.7 s" in text
        assert "saved $0.0104" in text
        status = str(app.query_one("#status").render())
        assert "$0.0000" in status
        # At 80 columns the run id stays on the task card, not cut off the
        # status line (end-to-end pass 2026-11-26).
        assert "175dde92" in text


async def test_a_failed_command_shows_its_exit_and_the_app_keeps_running() -> None:
    """F4."""
    failed = json.dumps(
        {
            "status": "failed",
            "result": {
                "terminal_payload": {
                    "status": "failed",
                    "terminal_failure_reason": "quality_gate_refused",
                }
            },
        }
    )
    runner = _Runner([], code=1, captured=failed, errors="onex delegate failed")
    app = _app(runner)
    async with app.run_test() as pilot:
        for key in "hi":
            await pilot.press(key)
        await pilot.press("enter")
        await pilot.pause()
        text = _log_text(app)
        # Amended 2026-12-06 (OMN-26620 Amendment 23, item 1): a failed task is
        # one plain sentence with its cause and fix; the internal code and the
        # "exit 1" line no longer reach the screen (AC113).
        assert "quality_gate_refused" not in text
        assert "exit 1" not in text
        assert "no answer passed its quality check" in text
        assert app.is_running


@click.group()
def _prompting_root() -> None:
    """A root whose doctor prompts."""


@_prompting_root.command("doctor")
@click.option("--key", prompt=True)
def _prompting_doctor(key: str) -> None:
    """Check this install (prompts, so it runs in the real terminal)."""


async def test_a_prompting_command_runs_in_the_real_terminal() -> None:
    """F5."""
    runner = _Runner([])
    app = OnexTui(root=_prompting_root, runner=runner, load_status=_status)
    async with app.run_test() as pilot:
        for key in "/doctor":
            await pilot.press("space" if key == " " else "slash" if key == "/" else key)
        await pilot.press("enter")
        await pilot.pause()
        assert runner.terminal_calls == [("doctor",)]
        assert _commands(runner) == []


async def test_status_bar_shows_the_model_and_delegation() -> None:
    """OMN-23413: delegation as it is, and no folder (it is system-wide)."""
    app = _app(_Runner([]))
    async with app.run_test() as pilot:
        await pilot.pause()
        status = str(app.query_one("#status").render())
        assert "Qwen3.8-27B" in status
        assert "delegation off" in status
        assert "~/" not in status


async def test_slash_quit_exits() -> None:
    """F6."""
    app = _app(_Runner([]))
    async with app.run_test() as pilot:
        for key in "/quit":
            await pilot.press("slash" if key == "/" else key)
        await pilot.press("enter")
        await pilot.pause()
    assert app.return_code == 0


async def test_up_and_down_recall_earlier_entries_when_the_palette_is_closed() -> None:
    """Earlier tasks and commands come back with the arrow keys, newest first."""
    app = _app(_Runner([], captured=_DELEGATED))
    async with app.run_test() as pilot:
        for entry in ("first", "second"):
            for key in entry:
                await pilot.press(key)
            await pilot.press("enter")
            await pilot.pause()
        prompt = app.query_one("#prompt")
        await pilot.press("up")
        assert prompt.value == "second"
        await pilot.press("up")
        assert prompt.value == "first"
        await pilot.press("down")
        assert prompt.value == "second"
        await pilot.press("down")
        assert prompt.value == ""


async def _type[T](pilot: Pilot[T], text: str) -> None:
    names = {" ": "space", "/": "slash", ":": "colon", ".": "full_stop", "-": "minus"}
    for key in text:
        await pilot.press(names.get(key, key))


async def test_shortcuts_lead_the_palette_like_coding_agent_tuis() -> None:
    app = _app(_Runner([]))
    async with app.run_test() as pilot:
        await pilot.press("slash")
        shown = [str(option.prompt) for option in app.query_one("#palette").options]
        names = [next(w for w in t.split() if w.startswith("/")) for t in shown]
        assert names[:4] == [
            # Amended 2026-12-06 (OMN-26620, operator ruling: /config and /model only): the menu and every hint name /config and /model, not /providers or /models.
            "/config",
            # Amended 2026-12-06 (OMN-26620, operator ruling: /config and /model only): the command is /config or /model; /providers and /models are no longer commands.
            "/model",
            "/delegation",
            "/dashboard",
        ]
        assert "/setup" not in names
        # Amended 2026-12-06 (OMN-26620, operator ruling: /config and /model only): the command is /config or /model; /providers and /models are no longer commands.
        assert not any("/models connections" in text for text in shown)


async def _press[T](pilot: Pilot[T], app: OnexTui, action: str) -> None:
    """The page's key for ``action``: the D+ pages have no buttons (review R9)."""
    await pilot.press({"save": "ctrl+s"}[action])
    await pilot.pause()


async def _open_config[T](
    pilot: Pilot[T], app: OnexTui, command: str = "/config"
) -> None:
    from omnimarket.nodes.node_onex_setup_effect.cli_tui import SetupScreen

    # Adding models is its own screen on the Model tab, opened from a
    # provider on /config (OMN-26688); these tests drive what it does.
    await _type(pilot, command)
    await pilot.press("enter")
    for _ in range(4):
        await pilot.pause()
    await app.open_add_models()
    for _ in range(6):
        await pilot.pause()
    assert isinstance(app.screen, SetupScreen)
    # Nothing fills a server URL in (OMN-23413): pick Local Model and type one,
    # as a user does; a hosted test switches provider after this.
    app.screen.query_one("#provider").value = "local"
    await pilot.pause()
    app.screen.query_one("#url").value = _OLLAMA_DEFAULT
    await pilot.pause()


async def test_config_finds_server_models_and_saves_the_ticked_ones(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Server provider: the list loads on its own; ticked ones are set up here."""
    monkeypatch.chdir(tmp_path)
    found = json.dumps({"status": "ready", "models": ["llama3.2", "qwen3:8b"]})
    runner = _Runner(
        [],
        by_command={
            ("models", "discover"): found,
            ("setup", "--no-interactive"): _SETUP_REPORT,
        },
    )
    app = _app(runner)
    async with app.run_test(size=(120, 44)) as pilot:
        await _open_config(pilot, app)
        assert not app.screen.query_one("#key").display
        assert not app.screen.query("#model")
        assert not app.screen.query("#find")
        await _wait_for_models(pilot)
        assert ("models", "discover", "--url", _OLLAMA_DEFAULT, "--json") in (
            runner.calls
        )
        assert [e.model_id for e in _found(app).entries] == ["llama3.2", "qwen3:8b"]
        _tick(app, "llama3.2", "qwen3:8b")
        assert runner.terminal_calls == []
        assert [e.model_id for e in _found(app).ticked] == ["llama3.2", "qwen3:8b"]
        await _press(pilot, app, "save")
        for _ in range(6):
            await pilot.pause()
        # Save stores the models only (no machine setup), in one command.
        assert not [c for c in runner.calls if c[0] == "setup"]
        assert _actions(runner)[-1] == (
            "models",
            "add",
            "local",
            "--url",
            _OLLAMA_DEFAULT,
            "--model",
            "llama3.2",
            "--model",
            "qwen3:8b",
            "--json",
        )
        text = _log_text(app)
        assert "Ready: Local Provider · llama3.2, qwen3:8b" in text
        assert "Welcome To OmniNode Delegation Onboarding" not in text


def _hosted_listing(
    count: int = 2, outcome: str = "listed", message: str | None = None
):
    from omnimarket.handlers.routing.byok_model_listing import (
        ModelByokListedModel,
        ModelByokModelListing,
    )

    seen: list[tuple[str, str]] = []
    models = [
        ModelByokListedModel(
            id="qwen/qwen3.8-27b",
            name="Qwen: Qwen3.8 27B",
            context_tokens=131072,
            input_usd_per_million=0.15,
            output_usd_per_million=0.6,
        ),
        ModelByokListedModel(
            id="openrouter/free", name="Free", input_usd_per_million=0.0
        ),
    ] + [
        ModelByokListedModel(id=f"vendor/model-{i:02d}", name=f"M{i}")
        for i in range(count - 2)
    ]

    def list_models(provider: str, key: str) -> ModelByokModelListing:
        seen.append((provider, key))
        return ModelByokModelListing(
            provider=provider,
            outcome=outcome,
            models=tuple(models) if outcome == "listed" else (),
            message=message,
        )

    return list_models, seen


async def test_config_takes_several_providers_and_keeps_keys_out_of_argv_and_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hosted provider: key, then its models with full details; a second provider too."""
    monkeypatch.chdir(tmp_path)
    list_models, seen = _hosted_listing()
    found = json.dumps({"status": "ready", "models": ["llama3.2"]})
    runner = _Runner([], by_command={("models", "discover"): found})
    app = OnexTui(
        root=_root, runner=runner, load_status=_status, list_models=list_models
    )
    async with app.run_test(size=(140, 50)) as pilot:
        await _open_config(pilot, app)
        screen = app.screen
        screen.query_one("#provider").value = "openrouter"
        await pilot.pause()
        assert screen.query_one("#key").display
        assert not screen.query_one("#url").display
        await _wait_for_models(pilot)
        assert seen == []  # no key, nothing sent
        screen.query_one("#key").value = "sk-or-secret-value"
        await _wait_for_models(pilot)
        assert seen == [("openrouter", "sk-or-secret-value")]
        rows = {e.model_id: e for e in _found(app).entries}
        qwen = rows["qwen/qwen3.8-27b"]
        # The provider's own context and price win; models.dev fills the rest.
        assert qwen.context_tokens == 131072
        assert str(qwen.input_usd_per_million) == "0.15"
        assert qwen.sources["price"] == "OpenRouter"
        assert qwen.capabilities["Tools"] == "yes"
        assert qwen.capabilities["Vision"] == "yes"
        assert qwen.max_output_tokens == 32768
        free = rows["openrouter/free"]
        assert free.output_usd_per_million is None  # not stated: never shown as free
        _tick(app, "qwen/qwen3.8-27b")
        assert app.screen._add_current()  # as Save does, per provider
        screen.query_one("#provider").value = "local"
        await _wait_for_models(pilot)
        await _wait_for_row(pilot, app, "llama3.2")
        _tick(app, "llama3.2")
        assert app.screen._add_current()  # as Save does, per provider
        basket = str(screen.query_one("#basket").render())
        assert "◈ qwen/qwen3.8-27b" in basket  # OMN-26620: no provider prefix
        assert "◈ llama3.2" in basket
        await _press(pilot, app, "save")
        await pilot.pause()
        for _ in range(6):
            await pilot.pause()
        adds = [call for call in runner.calls if call[:2] == ("models", "add")]
        assert [call[2] for call in adds] == ["openrouter", "local"]
        assert runner.stdins[runner.calls.index(adds[0])] == "sk-or-secret-value\n"
        assert all("sk-or-secret-value" not in " ".join(call) for call in runner.calls)
        assert "sk-or-secret-value" not in _log_text(app)


async def test_wait_for_models_waits_for_a_listing_slower_than_the_fixed_pause(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """W1: the helper waits on the listing worker, not a fixed 1.2 s.

    On a loaded CI runner the worker ended after the fixed pause, so a test went
    on with an empty table (``KeyError: 'llama3.2'``, ``Tick at least one model
    first``) while passing alone.
    """
    from omnimarket.handlers.routing.byok_model_listing import (
        ModelByokListedModel,
        ModelByokModelListing,
    )

    monkeypatch.chdir(tmp_path)

    def slow_list_models(provider: str, key: str) -> ModelByokModelListing:
        time.sleep(2.5)  # longer than the helper's old fixed pause of 0.8 + 0.4 s
        return ModelByokModelListing(
            provider=provider,
            outcome="listed",
            models=(ModelByokListedModel(id="vendor/slow-model", name="Slow"),),
            message=None,
        )

    app = OnexTui(
        root=_root,
        runner=_Runner([]),
        load_status=_status,
        list_models=slow_list_models,
    )
    async with app.run_test(size=(140, 50)) as pilot:
        await _open_config(pilot, app)
        app.screen.query_one("#provider").value = "openrouter"
        await pilot.pause()
        app.screen.query_one("#key").value = "sk-or-secret-value"
        await _wait_for_models(pilot)
        assert [e.model_id for e in _found(app).entries] == ["vendor/slow-model"]


async def test_a_long_list_is_searchable_and_ticks_survive_searching() -> None:
    """F7: search narrows the rows; a tick made before it is kept, in tick order."""
    from textual.widgets import DataTable

    list_models, _ = _hosted_listing(count=30)
    app = OnexTui(
        root=_root, runner=_Runner([]), load_status=_status, list_models=list_models
    )
    async with app.run_test(size=(140, 50)) as pilot:
        await _open_config(pilot, app)
        screen = app.screen
        screen.query_one("#provider").value = "openrouter"
        await pilot.pause()
        screen.query_one("#key").value = "sk-or-long-list"
        await _wait_for_models(pilot)
        table = _found(app)
        rows = table.query_one(DataTable)
        assert rows.row_count == 30
        _tick(app, "vendor/model-07")
        table.query_one("#mt-search").value = "qwen"
        await pilot.pause()
        assert rows.row_count == 1
        rows.focus()
        await pilot.press("space")  # the keyboard tick on the one shown row
        await pilot.pause()
        table.query_one("#mt-search").value = ""
        await pilot.pause()
        assert [e.model_id for e in table.ticked] == [
            "vendor/model-07",
            "qwen/qwen3.8-27b",
        ]
        assert app.screen._add_current()  # as Save does, per provider
        assert "◈ vendor/model-07  ◈ qwen/qwen3.8-27b" in str(
            screen.query_one("#basket").render()
        )


async def test_config_lists_the_providers_own_ids_exactly_and_no_catalogue_only_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AC21: the provider's list decides which models exist and their exact ids;
    a model only models.dev knows is never offered."""
    from omnimarket.handlers.model_catalog import ModelsDevIndex
    from omnimarket.handlers.routing.byok_model_listing import list_byok_models
    from omnimarket.nodes.node_onex_setup_effect import cli_tui

    capture = Path(__file__).parents[3] / "fixtures/openrouter_models_2026_11_20.json"
    body = json.loads(capture.read_text(encoding="utf-8"))
    listing = list_byok_models("openrouter", "key", get=lambda **_: body)
    only_in_catalogue = ("openrouter", "vendor/only-in-models-dev")
    monkeypatch.setattr(
        cli_tui,
        "_default_index",
        lambda: ModelsDevIndex(
            models={**_MODELS_DEV, only_in_catalogue: {"name": "Catalogue only"}},
            fetched_at="2026-11-12T00:00:00+00:00",
            stale=False,
            error=None,
        ),
    )
    app = OnexTui(
        root=_root,
        runner=_Runner([]),
        load_status=_status,
        list_models=lambda _provider, _key: listing,
    )
    async with app.run_test(size=(140, 50)) as pilot:
        await _open_config(pilot, app)
        app.screen.query_one("#provider").value = "openrouter"
        await pilot.pause()
        app.screen.query_one("#key").value = "sk-or-test"
        await _wait_for_models(pilot)
        shown = sorted(entry.model_id for entry in _found(app).entries)
    assert shown == sorted(row["id"] for row in body["data"])
    assert only_in_catalogue[1] not in shown


async def test_a_refused_key_shows_the_provider_message_and_lists_nothing() -> None:
    list_models, _ = _hosted_listing(outcome="rejected", message="Invalid API key")
    app = OnexTui(
        root=_root, runner=_Runner([]), load_status=_status, list_models=list_models
    )
    async with app.run_test(size=(120, 50)) as pilot:
        await _open_config(pilot, app)
        screen = app.screen
        screen.query_one("#provider").value = "openai"
        await pilot.pause()
        screen.query_one("#key").value = "sk-bad-key-value"
        await _wait_for_models(pilot)
        # Amended 2026-12-06 (OMN-26620 Amendment 23, item 5): the note shows our
        # own plain words for a refused key, never the provider's text
        # ("Invalid API key"); test_a23_w15_config_note_omn26620.py asserts the words.
        note = str(screen.query_one("#note").render())
        assert "Invalid API key" not in note
        assert "refused this key" in " ".join(note.split())
        assert not screen.query_one("#found").display


async def test_switching_provider_clears_the_previous_list_and_ticks() -> None:
    list_models, _ = _hosted_listing()
    app = OnexTui(
        root=_root, runner=_Runner([]), load_status=_status, list_models=list_models
    )
    async with app.run_test(size=(120, 50)) as pilot:
        await _open_config(pilot, app)
        screen = app.screen
        screen.query_one("#provider").value = "openrouter"
        await pilot.pause()
        screen.query_one("#key").value = "sk-or-switching"
        await _wait_for_models(pilot)
        _tick(app, "openrouter/free")
        screen.query_one("#provider").value = "gemini"
        await pilot.pause()
        assert not screen.query_one("#found").display
        assert _found(app).ticked == ()
        await _press(pilot, app, "save")
        assert "at least one model" in str(screen.query_one("#note").render())


async def test_config_refuses_to_save_with_no_model_selected() -> None:
    runner = _Runner([])
    app = _app(runner)
    async with app.run_test(size=(100, 44)) as pilot:
        await _open_config(pilot, app)
        await _press(pilot, app, "save")
        await pilot.pause()
        assert "at least one model" in str(app.screen.query_one("#note").render())
        assert not [call for call in runner.calls if call[0] == "setup"]


async def test_config_refusal_note_survives_the_late_auto_find() -> None:
    """The auto-find that the typed URL starts lands after Save was refused.

    On a loaded runner the find result arrives between the Save press and the
    note read, so the refusal note must not be replaced by the find's own text.
    """
    runner = _Runner([])
    app = _app(runner)
    async with app.run_test(size=(100, 44)) as pilot:
        await _open_config(pilot, app)
        await _press(pilot, app, "save")
        await _wait_for_models(pilot)
        assert "at least one model" in str(app.screen.query_one("#note").render())


def _selected_rows(*, connection: bool) -> dict[tuple[str, ...], str]:
    """`models list` and `models connections` as the CLI prints them."""
    rows = "\n".join(
        json.dumps(row)
        for row in (
            {
                "provider": "openrouter",
                "set_up": True,
                "models": ["qwen/qwen3.8-27b"],
                "last_test": {"model": "qwen/qwen3.8-27b", "status": "passed"},
            },
            {"provider": "ollama", "set_up": True, "models": ["llama3.2"]},
        )
    )
    named = {
        "connection_id": "lab-server",
        "provider": "openai_compatible",
        "url": "http://127.0.0.1:8085",
        "models": ["Qwen3.8-27B"],
        "native_messages": True,
    }
    listing = {"status": "ready", "connections": [named] if connection else []}
    return {("models", "list"): rows, ("models", "connections"): json.dumps(listing)}


async def test_delegation_asks_for_nothing_and_shows_the_selected_models() -> None:
    """F8: no URL, model or credential field, and no models table: the Model
    tab lists the stored selection (OMN-26688, operator 2026-11-26)."""
    from textual.widgets import Input

    from omnimarket.nodes.node_onex_setup_effect.cli_tui import DelegationScreen

    runner = _Runner([], by_command=_selected_rows(connection=False))
    app = _app(runner)
    async with app.run_test(size=(140, 44)) as pilot:
        await _type(pilot, "/delegation")
        await pilot.press("enter")
        await pilot.pause()
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, DelegationScreen)
        typed = [i.id for i in screen.query(Input) if i.id != "mt-search"]
        assert typed == []
        assert list(screen.query("ModelTable")) == []


async def test_delegation_hook_mode_runs_the_design_commands_on_and_off() -> None:
    from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
        tui_design,
    )

    hook = tui_design().delegation
    runner = _Runner([], by_command=_selected_rows(connection=False))

    # Amended 2026-12-06 (OMN-26620 Amendment 23, item 26): status read again
    # follows the switch, as Claude Code's does; a read that disagrees is now
    # said in amber, not with a tick.
    async def follows() -> ModelTuiStatus:
        switched = [c[1] for c in runner.calls if c[:1] == ("delegation",)]
        on = [s for s in switched if s in ("on", "off")][-1:] == ["on"]
        return ModelTuiStatus(model="Qwen3.8-27B", delegation="hook" if on else "off")

    app = OnexTui(root=_root, runner=runner, load_status=follows)
    async with app.run_test(size=(140, 44)) as pilot:
        await _type(pilot, "/delegation")
        await pilot.press("enter")
        await pilot.pause()
        await pilot.pause()
        app.screen.set_all(True)
        await pilot.press("ctrl+s")  # no Save button (OMN-26688)
        for _ in range(6):
            await pilot.pause()
        assert _actions(runner)[-len(hook.enable) :] == list(hook.enable)
        assert hook.switched_on.rstrip(".") in _log_text(app)
        assert "Welcome To OmniNode" not in _log_text(app)  # one line only

        # The tab stays open: switch off from the same screen.
        app.screen.set_all(False)
        await pilot.press("ctrl+s")  # no Save button (OMN-26688)
        for _ in range(6):
            await pilot.pause()
        assert _actions(runner)[-len(hook.disable) :] == list(hook.disable)
        assert "Claude Code delegation is off." in _log_text(app)


async def test_delegation_refuses_to_turn_on_with_no_selected_model() -> None:
    """F8: without a model there is nothing to delegate to, so nothing runs."""
    from omnimarket.nodes.node_onex_setup_effect.cli_tui import DelegationScreen
    from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
        tui_design,
    )

    empty = {("models", "list"): "", ("models", "connections"): ""}
    runner = _Runner([], by_command=empty)
    app = _app(runner)
    async with app.run_test(size=(140, 44)) as pilot:
        await _type(pilot, "/delegation")
        await pilot.press("enter")
        await pilot.pause()
        await pilot.pause()
        before = len(runner.calls)
        app.screen.set_all(True)
        await pilot.press("ctrl+s")  # no Save button (OMN-26688)
        await pilot.pause()
        assert isinstance(app.screen, DelegationScreen)
        assert tui_design().delegation.no_models in str(
            app.screen.query_one("#dnote").render()
        )
        assert len(runner.calls) == before


async def test_model_lists_set_up_models_and_makes_the_choice_first() -> None:
    """F9: /model shows the same table; Enter makes a model first."""
    from textual.widgets import DataTable

    rows = "\n".join(
        json.dumps(row)
        for row in (
            {"provider": "gemini", "set_up": False, "models": []},
            {
                "provider": "local",
                "set_up": True,
                "models": ["llama3.2", "qwen3:8b"],
                "tried_first": True,
                "first_model": "llama3.2",
                "local_models": [
                    {"model": name, "base_url": f"http://192.0.2.10:{port}"}
                    | {"backend_id": f"local-{port}"}
                    | {"last_test": {"model": name, "status": "passed"}}
                    for name, port in (("llama3.2", 8000), ("qwen3:8b", 8001))
                ],
            },
        )
    )
    runner = _Runner([], by_command={("models", "list"): rows})
    app = _app(runner)
    async with app.run_test(size=(140, 40)) as pilot:
        await _type(pilot, "/model")
        await pilot.press("enter")
        await pilot.pause()
        await pilot.pause()
        table = app.screen.query_one("#models")
        assert [e.model_id for e in table.entries] == ["llama3.2", "qwen3:8b"]
        # AC73: the pick is row 1.
        first = [str(c) for c in table.query_one(DataTable).get_row_at(0)]
        assert first[:2] == ["1", "llama3.2 on 192.0.2.10:8000"], first
        assert table.query_one(DataTable).has_focus
        await pilot.press("down", "enter")
        for _ in range(6):
            await pilot.pause()
        url = ("--url", "http://192.0.2.10:8001")
        assert _actions(runner)[-1] == ("models", "first", "local", "qwen3:8b", *url)
        said = "qwen3:8b on 192.0.2.10:8001 is now tried first (Local Provider)"
        assert said in " ".join(_log_text(app).split())
        # AC75: no Auto key on this page.
        # amendment 16 AC63: o (Auto) is gone; it runs nothing.
        done = len(_actions(runner))
        await pilot.press("o")
        for _ in range(6):
            await pilot.pause()
        assert len(_actions(runner)) == done


async def test_the_table_says_when_a_provider_list_has_expired(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """OMN-23413, operator decision 23413-AC4-SHOWEXPIRED (2026-11-22): once the
    24-hour provider list has expired the table says so (AC4: a stale catalogue
    fails visibly), and while it is fresh it says nothing; models.dev still
    fills the facts after expiry (23413-G10-FALLBACK). The words are the
    configured ones (model_table.listing_expired, AC27)."""
    import os

    from textual.widgets import DataTable

    from omnimarket.handlers import model_catalog
    from omnimarket.handlers.routing.byok_model_listing import (
        ModelByokListedModel,
        ModelByokModelListing,
    )
    from omnimarket.nodes.node_onex_setup_effect import cli_model_table
    from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
        tui_design,
    )

    monkeypatch.setattr(model_catalog, "_onex_home", lambda: tmp_path)
    configured = tui_design().model_table.listing_expired
    rows = json.dumps(
        {"provider": "openrouter", "set_up": True, "models": ["qwen/qwen3.8-27b"]}
    )

    async def shown_row() -> str:
        app = _app(_Runner([], by_command={("models", "list"): rows}))
        async with app.run_test(size=(160, 40)) as pilot:
            await _type(pilot, "/model")
            await pilot.press("enter")
            await pilot.pause()
            await pilot.pause()
            grid = app.screen.query_one("#models").query_one(DataTable)
            assert len(app.screen.query_one("#models").entries) == 1
            # Review R6: the context is in Details, not in the row.
            details = app.screen.query_one("#model-text").render()
            row = "  ".join(str(cell) for cell in grid.get_row_at(0))
            return f"{row}  {details}"

    # No list was ever kept: nothing has expired, so no marker either.
    never = await shown_row()
    assert "262k" in never
    assert configured not in never, never

    model_catalog.remember_provider_listing(
        ModelByokModelListing(
            provider="openrouter",
            outcome="listed",
            models=(
                ModelByokListedModel(
                    id="qwen/qwen3.8-27b", name="Qwen listed", context_tokens=16_000
                ),
            ),
        )
    )
    fresh = await shown_row()
    assert "16k" in fresh  # the provider's own list
    assert configured not in fresh, fresh

    os.utime(model_catalog._listing_path("openrouter", tmp_path), (0, 0))
    expired = await shown_row()
    assert "262k" in expired  # models.dev fills the facts
    assert configured in expired, (
        f"the table shows no {configured!r} marker after the provider list "
        f"expired: {expired}"
    )

    # The words are read from the configuration, not written into the code.
    real_table = cli_model_table._table()
    monkeypatch.setattr(
        cli_model_table,
        "_table",
        lambda: real_table.model_copy(update={"listing_expired": "LIST GONE STALE"}),
    )
    reworded = await shown_row()
    assert "LIST GONE STALE" in reworded, reworded
    assert configured not in reworded, reworded


async def test_model_with_nothing_set_up_points_to_setup() -> None:
    from omnimarket.nodes.node_onex_setup_effect import cli_tui

    app = _app(_Runner([], by_command={("models", "list"): ""}))
    async with app.run_test() as pilot:
        await _type(pilot, "/model")
        await pilot.press("enter")
        for _ in range(6):  # the tab opens at once; the setup read fills it
            await pilot.pause()
        note = str(app.screen.query_one("#pnote").render())
        # AC75: the new sentence for no models.
        assert cli_tui._say("model_none") in note, note
        # Amended 2026-12-06 (OMN-26620, operator ruling: /config and /model only): the menu and every hint name /config and /model, not /providers or /models.
        assert "on Providers (/config)" in note, note


async def test_clear_empties_the_output() -> None:
    app = _app(_Runner([]))
    async with app.run_test() as pilot:
        await _type(pilot, "/clear")
        await pilot.press("enter")
        await pilot.pause()
        assert _log_text(app).strip() == ""


def test_config_providers_follow_declared_then_catalogue_order() -> None:
    """Declared providers stay first, followed by catalog entries."""
    from omnimarket.nodes.node_onex_setup_effect import cli_tui
    from omnimarket.nodes.node_onex_setup_effect.models.model_setup_provider_traits import (
        setup_provider_traits,
    )

    traits = setup_provider_traits()
    choices = cli_tui._picker()
    # The file's order first, then the shipped catalog list.
    assert choices == tuple(  # less a provider its feature flag keeps off
        e for e in traits.picker_providers() if provider_turned_off(e.provider) is None
    )
    declared = [e.provider for e in traits.picker]
    catalog = [e.provider for e in choices if e.provider not in declared]
    assert [e.provider for e in choices if e.provider in declared] == [
        p for p in declared if provider_turned_off(p) is None
    ]
    assert choices.index(next(e for e in choices if e.provider == "local")) < min(
        choices.index(next(e for e in choices if e.provider == p)) for p in catalog
    )
    # One entry for every OpenAI-compatible server: no separate Ollama or vLLM.
    assert [e.provider for e in choices if e in traits.picker] == [
        name
        for name in [
            "gemini",
            "openai",
            "openrouter",
            "reflection",
            # Operator 2026-11-26: more providers. setup already adds and lists
            # both (onex models add anthropic|glm; each backend's models_url).
            "anthropic",
            "glm",
            # Operator 2026-11-26, from its own docs (OMN-26688).
            "hopscotch",
            # Operator 2026-11-26, from its own docs (OMN-26688).
            "opencode",
            "opencode-go",
            "local",
            # PROVIDERS-10-A (OMN-27629): a hosted server with a key is its own entry.
            "openai_compatible",
        ]
        if provider_turned_off("hopscotch") is None or name != "hopscotch"
    ]
    assert [e.provider for e in choices if not cli_tui._hosted(e.provider)] == [
        "local",
        "openai_compatible",
    ]
    assert not hasattr(cli_tui, "_default_url")  # no made-up server URL
    assert all(entry.hint for entry in choices)
    for entry in choices:
        assert cli_tui._hosted(entry.provider) is not traits.needs_url(entry.provider)
    assert "openrouter.ai/keys" in cli_tui._hint("openrouter")
    assert "platform.claude.com/settings/keys" in cli_tui._hint("anthropic")
    assert "z.ai/manage-apikey/apikey-list" in cli_tui._hint("glm")


async def test_entering_a_key_loads_the_models_without_pressing_find() -> None:
    """The list follows the key: no button, one read, only the latest key."""
    list_models, seen = _hosted_listing()
    app = OnexTui(
        root=_root, runner=_Runner([]), load_status=_status, list_models=list_models
    )
    async with app.run_test(size=(120, 50)) as pilot:
        await _open_config(pilot, app)
        screen = app.screen
        assert not screen.query("#find")
        screen.query_one("#provider").value = "openrouter"
        await pilot.pause()
        screen.query_one("#key").value = "sk-or"
        await pilot.pause(1.2)
        assert seen == []  # too short to be a key: nothing is sent
        # No wall-clock gap between the two keys: a loaded runner stretched the
        # old 0.2 s pause past the debounce, so the first key was read in time.
        screen.query_one("#key").value = "sk-or-first-attempt"
        screen.query_one("#key").value = "sk-or-final-key-value"
        await pilot.pause(1.5)
        assert seen == [("openrouter", "sk-or-final-key-value")]
        assert len(_found(app).entries) == 2
        assert "2 models found" in str(screen.query_one("#note").render())


async def test_a_second_debounce_for_the_key_already_read_does_not_read_it_again() -> (
    None
):
    """A debounce that fires late (a loaded runner) finds the list already read."""
    list_models, seen = _hosted_listing()
    app = OnexTui(
        root=_root, runner=_Runner([]), load_status=_status, list_models=list_models
    )
    async with app.run_test(size=(120, 50)) as pilot:
        await _open_config(pilot, app)
        screen = app.screen
        screen.query_one("#provider").value = "openrouter"
        await pilot.pause()
        screen.query_one("#key").value = "sk-or-final-key-value"
        await pilot.pause(1.5)
        assert seen == [("openrouter", "sk-or-final-key-value")]
        screen._auto_find()
        await pilot.pause(0.5)
        assert seen == [("openrouter", "sk-or-final-key-value")]


async def test_enter_on_a_partial_command_runs_the_highlighted_entry() -> None:
    from omnimarket.nodes.node_onex_setup_effect.cli_tui import ProvidersScreen

    app = _app(_Runner([]))
    async with app.run_test(size=(120, 50)) as pilot:
        # Amended 2026-12-06 (OMN-26620, operator ruling: /config and /model only): the menu and every hint name /config and /model, not /providers or /models.
        await _type(pilot, "/conf")
        await pilot.press("enter")
        await pilot.pause()
        assert isinstance(app.screen, ProvidersScreen)
        assert "no onex command matches" not in _log_text(app)


async def test_every_model_is_listed_with_no_cap_and_any_number_can_be_ticked() -> None:
    list_models, _ = _hosted_listing(count=466)
    app = OnexTui(
        root=_root, runner=_Runner([]), load_status=_status, list_models=list_models
    )
    async with app.run_test(size=(120, 50)) as pilot:
        await _open_config(pilot, app)
        screen = app.screen
        screen.query_one("#provider").value = "openrouter"
        await pilot.pause()
        screen.query_one("#key").value = "sk-or-every-model"
        await _wait_for_models(pilot)
        assert len(_found(app).entries) == 466
        _tick(app, *(e.model_id for e in _found(app).entries))
        await pilot.pause()
        assert app.screen._add_current()  # as Save does, per provider
        basket = str(screen.query_one("#basket").render())
        assert basket.count("◈") == 466  # one mark per model


async def test_a_failed_setup_step_shows_its_fix_and_no_ready_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    failed = json.dumps(
        {
            "observations": [
                {"step": "preflight", "status": "success", "changed": False},
                {
                    "step": "models",
                    "status": "failed",
                    "changed": False,
                    "evidence": {},
                    "fix": "start Ollama, then run /config again",
                },
            ]
        }
    )
    del failed  # a refused add prints its reason on stderr, as the CLI does
    found = json.dumps({"status": "ready", "models": ["llama3.2"]})
    runner = _Runner(
        [],
        code=1,
        errors="Error: start Ollama, then run /config again\n",
        by_command={("models", "discover"): found},
    )
    app = _app(runner)
    async with app.run_test(size=(120, 50)) as pilot:
        await _open_config(pilot, app)
        await _wait_for_models(pilot)
        _tick(app, "llama3.2")
        await _press(pilot, app, "save")
        for _ in range(6):
            await pilot.pause()
        text = _log_text(app)
        assert (
            "llama3.2 were not added: start Ollama, then run /config again"  # no "Error: " (plain_reason)
            in text
        )
        assert "Ready:" not in text


async def test_setup_is_not_a_tui_command_config_is() -> None:
    """/config collects the choices and runs onex setup, so /setup is not a second
    way in: it is neither listed nor run, and says how to find the commands."""
    from omnimarket.nodes.node_onex_setup_effect.cli_tui import SetupScreen

    runner = _Runner([])
    app = _app(runner)
    async with app.run_test(size=(120, 50)) as pilot:
        await _type(pilot, "/setup ")
        await pilot.press("backspace", "enter")
        await pilot.pause()
        assert not isinstance(app.screen, SetupScreen)
        # Amended 2026-12-06 (OMN-26620, screen review R1-19)
        assert "No command called /setup. Type / to see the list." in _log_text(app)
        assert not [call for call in runner.calls if call[0] == "setup"]


# The Config tab's guided-setup test went with Ctrl+G (AC61); see
# test_add_provider_in_app_omn26620.


async def test_save_stays_on_screen_with_a_long_list_and_ctrl_s_saves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
        tui_design,
    )

    monkeypatch.chdir(tmp_path)
    list_models, _ = _hosted_listing(count=466)
    runner = _Runner([], by_command={("setup", "--no-interactive"): _SETUP_REPORT})
    app = OnexTui(
        root=_root, runner=runner, load_status=_status, list_models=list_models
    )
    async with app.run_test(size=(100, 30)) as pilot:
        await _open_config(pilot, app)
        screen = app.screen
        screen.query_one("#provider").value = "openrouter"
        await pilot.pause()
        screen.query_one("#key").value = "sk-or-long-list"
        await _wait_for_models(pilot)
        # Review R9 replaced the Save and Cancel buttons with the hint line.
        hint = screen.query_one("#hint")
        assert hint.region.height == 1
        assert hint.region.bottom <= 30
        assert str(hint.render()) == tui_design().words["hint_add_models"]
        _tick(app, "qwen/qwen3.8-27b")
        await pilot.pause()
        await pilot.press("ctrl+s")
        await pilot.pause()
        await pilot.pause()
        assert any(call[:3] == ("models", "add", "openrouter") for call in runner.calls)


async def test_models_that_fail_to_add_are_not_called_ready(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ready names only what was set up; a failed extra shows its error."""
    monkeypatch.chdir(tmp_path)
    found = json.dumps({"status": "ready", "models": ["big-27b", "small-1b"]})

    class _AddFails(_Runner):
        async def stream(
            self,
            argv: tuple[str, ...],
            emit: Callable[[str], None],
            stdin: str | None = None,
        ) -> int:
            if argv[:2] == ("models", "add"):
                self.calls.append(argv)
                self.stdins.append(stdin)
                emit("Error: small-1b did not answer")
                return 1
            return await super().stream(argv, emit, stdin)

    runner = _AddFails(
        [],
        by_command={
            ("models", "discover"): found,
            ("setup", "--no-interactive"): _SETUP_REPORT,
        },
    )
    app = _app(runner)
    async with app.run_test(size=(100, 44)) as pilot:
        await _open_config(pilot, app)
        await _wait_for_models(pilot)
        _tick(app, "big-27b", "small-1b")
        await pilot.pause()
        await _press(pilot, app, "save")
        for _ in range(6):
            await pilot.pause()
        text = _log_text(app)
        # One command stores both, so a refusal stores neither and says why.
        assert "big-27b, small-1b were not added: small-1b did not answer" in text
        assert "Ready:" not in text


async def test_switching_provider_keeps_a_typed_url() -> None:
    app = _app(_Runner([]))
    async with app.run_test(size=(120, 44)) as pilot:
        await _open_config(pilot, app)
        screen = app.screen
        screen.query_one("#url").value = "http://gpu-box:8000"
        screen.query_one("#provider").value = "openrouter"
        await pilot.pause()
        screen.query_one("#provider").value = "local"
        await pilot.pause()
        assert screen.query_one("#url").value == "http://gpu-box:8000"


async def test_model_names_each_local_model_by_the_server_that_runs_it() -> None:
    """An Ollama model added by URL is shown as Ollama, with what Ollama said;
    a value no source states shows the unknown mark, never '?' or a made-up one."""
    from rich.text import Text
    from textual.widgets import DataTable

    from omnimarket.models.model_local_server_details import ModelLocalServerDetails

    rows = json.dumps(
        {
            "provider": "local",
            "set_up": True,
            "models": ["Qwen3.8-27B", "saluki:latest"],
            "local_models": [
                {
                    "model": "Qwen3.8-27B",
                    "base_url": "http://vllm.test:8000",
                    "backend_id": "local-url",
                },
                {
                    "model": "saluki:latest",
                    "base_url": "http://ollama.test:11434",
                    "backend_id": "local-url-2",
                },
            ],
        }
    )
    asked: list[tuple[str, tuple[str, ...]]] = []

    def read_server(base: str, models: tuple[str, ...]):
        asked.append((base, models))
        if "ollama" in base:
            return {
                "saluki:latest": ModelLocalServerDetails(
                    server="Ollama",
                    context_tokens=40960,
                    capabilities={"Tools": "yes"},
                )
            }
        return {"Qwen3.8-27B": ModelLocalServerDetails(server="vLLM")}

    app = OnexTui(
        root=_root,
        runner=_Runner([], by_command={("models", "list"): rows}),
        load_status=_status,
        read_server=read_server,
    )
    async with app.run_test(size=(160, 40)) as pilot:
        await _type(pilot, "/model")
        await pilot.press("enter")
        await pilot.pause()
        await pilot.pause()
        assert sorted(asked) == [
            ("http://ollama.test:11434", ("saluki:latest",)),
            ("http://vllm.test:8000", ("Qwen3.8-27B",)),
        ]
        grid = app.screen.query_one("#models").query_one(DataTable)
        # OMN-26620: the Model tab names the server in the model cell.
        cells = {
            str(grid.get_row_at(i)[1]): [str(c) for c in grid.get_row_at(i)]
            for i in range(grid.row_count)
            if str(grid.get_row_at(i)[1])
        }
        ollama = next(v for k, v in cells.items() if "saluki:latest" in k)
        vllm = next(v for k, v in cells.items() if "Qwen3.8-27B" in k)
        assert "saluki:latest on ollama.test:11434" in ollama[1].replace("\n", " ")
        assert "Ollama" in ollama[2], ollama
        assert "Qwen3.8-27B on vllm.test:8000" in vllm[1].replace("\n", " ")
        # Review R6: the context is in Details, for the row under the cursor.
        said = {}
        for at in range(grid.row_count):
            if not str(grid.get_row_at(at)[1]):
                continue
            grid.move_cursor(row=at)
            await pilot.pause()
            shown = str(app.screen.query_one("#model-text").render())
            said[str(grid.get_row_at(at)[1]).split()[0]] = " ".join(shown.split())
        assert "Context 41k tokens" in said["saluki:latest"], said
        assert "Context Not measured" in said["Qwen3.8-27B"], said
        assert not any("?" in c for row in cells.values() for c in row)
        assert isinstance(grid.get_row_at(0)[1], Text)


# The regressions the tabs and one-click ticks guard against:
#   T1: Tab and Shift+Tab do not cycle between /config, /model, /delegation tabs,
#       or clicking a tab does not open it.
#   T2: Clicking a model row in /config does not tick it, or the list does not
#       receive keyboard focus on load.
#   T3: Saving /config with no models ticked fails to show a warning, or runs an
#       action despite the warning.
#   T4: /delegation prints the full setup output instead of a single result
#       line, or omits the failing step name and its fix.
#   T5: The local model server is queried more than once, or a 404/405 response
#       to the Anthropic Messages route is not treated as "no".


async def test_tab_and_shift_tab_cycle_the_three_screens_and_a_click_opens_one() -> (
    None
):
    """T1."""
    from omnimarket.nodes.node_onex_setup_effect.cli_tui import (
        DashboardScreen,
        DelegationScreen,
        DockerScreen,
        ModelPickScreen,
        ProvidersScreen,
        SetupScreen,
    )

    app = _app(_Runner([], by_command=_selected_rows(connection=False)))
    async with app.run_test(size=(140, 44)) as pilot:
        await _open_config(pilot, app)  # adding models, on the Model tab
        seen = [type(app.screen)]
        for _ in range(5):  # five tabs, then round to the first again
            await pilot.press("tab")
            for _ in range(4):
                await pilot.pause()
            seen.append(type(app.screen))
        assert seen == [
            SetupScreen,
            DelegationScreen,
            DashboardScreen,
            DockerScreen,
            ProvidersScreen,
            ModelPickScreen,
        ]
        await pilot.press("shift+tab")  # back from Model is Config
        for _ in range(4):
            await pilot.pause()
        assert isinstance(app.screen, ProvidersScreen)
        await pilot.click("#tab-model")  # tabs on top (operator 2026-12-04)
        await pilot.pause()
        await pilot.pause()
        assert isinstance(app.screen, ModelPickScreen)


class _HeldDiscoverRunner(_Runner):
    """A runner whose `models discover` waits until the test lets it answer."""

    def __init__(self) -> None:
        super().__init__([], by_command=_selected_rows(connection=False))
        self.release = asyncio.Event()

    async def capture(
        self, argv: tuple[str, ...], stdin: str | None = None
    ) -> tuple[int, str, str]:
        if argv[:2] == ("models", "discover"):
            self.calls.append(argv)
            await self.release.wait()
            return 0, json.dumps({"status": "ready", "models": ["llama3.2"]}), ""
        return await super().capture(argv, stdin)


async def test_a_list_that_answers_after_the_config_tab_was_left_is_dropped() -> None:
    """The list answers after the user tabbed away (a slow runner answers late,
    as in CI, after the screen is gone but before its worker is cancelled):
    nothing is read from the departed screen and nothing raises."""
    from omnimarket.nodes.node_onex_setup_effect.cli_tui import (
        DelegationScreen,
        SetupScreen,
    )

    runner = _HeldDiscoverRunner()
    app = _app(runner)
    async with app.run_test(size=(140, 44)) as pilot:
        await _open_config(pilot, app)
        setup = app.screen
        assert isinstance(setup, SetupScreen)
        loading = asyncio.create_task(setup._find())
        await pilot.pause()
        assert not loading.done()  # `models discover` is still out
        await pilot.press("tab")  # the add screen is the Model tab's
        for _ in range(6):
            await pilot.pause()
        assert isinstance(app.screen, DelegationScreen)
        runner.release.set()
        await loading  # the late answer lands on a screen that is gone


async def test_one_click_ticks_a_row_and_the_list_takes_focus_when_it_loads() -> None:
    """T2."""
    from textual.widgets import DataTable

    list_models, _ = _hosted_listing()
    app = OnexTui(
        root=_root, runner=_Runner([]), load_status=_status, list_models=list_models
    )
    async with app.run_test(size=(140, 50)) as pilot:
        await _open_config(pilot, app)
        app.screen.query_one("#provider").value = "openrouter"
        await pilot.pause()
        app.screen.query_one("#key").value = "sk-or-one-click"
        await _wait_for_models(pilot)
        rows = _found(app).query_one(DataTable)
        assert rows.has_focus
        await pilot.click(rows, offset=(30, 1))  # the second row (no header), once
        await pilot.pause()
        assert len(_found(app).ticked) == 1


async def test_saving_with_nothing_ticked_warns_and_runs_nothing() -> None:
    """T3."""
    from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
        tui_design,
    )

    runner = _Runner([])
    app = _app(runner)
    async with app.run_test(size=(120, 44)) as pilot:
        await _open_config(pilot, app)
        # The URL just typed starts an auto find; let it end first, or on a slow
        # runner its "no models found" lands after the warning and replaces it.
        await _wait_for_models(pilot)
        await app.workers.wait_for_complete()
        await pilot.press("ctrl+s")
        await pilot.pause()
        assert tui_design().delegation.nothing_ticked in str(
            app.screen.query_one("#note").render()
        )
        assert not [call for call in runner.calls if call[0] == "setup"]


async def test_a_failed_switch_prints_one_line_with_the_step_and_its_fix() -> None:
    """T4: setup's banner and step list never reach the pane; the stopping step does."""
    stopped = json.dumps(
        {
            "observations": [
                {"step": "preflight", "status": "success"},
                {
                    "step": "claude-plugin",
                    "status": "action_required",
                    "fix": "Install or repair the customer asset bundle. The rest.",
                },
            ]
        }
    )
    rows = _selected_rows(connection=False)
    runner = _SetupFailureRunner(
        ["Welcome To OmniNode Delegation Onboarding"],
        code=1,
        by_command={**rows, ("delegation", "on"): stopped},  # OMN-23413: global switch
    )
    app = _app(runner)
    async with app.run_test(size=(140, 44)) as pilot:
        await _type(pilot, "/delegation")
        await pilot.press("enter")
        await pilot.pause()
        await pilot.pause()
        app.screen.set_all(True)
        await pilot.press("ctrl+s")  # no Save button (OMN-26688)
        await pilot.pause()
        await pilot.pause()
        text = _log_text(app)
        # The outcome shows on the tab: read it as plain text, wrap undone.
        flat = " ".join(str(app.screen.query_one("#dnote").render()).split())
        # Amended 2026-12-06 (OMN-26620, operator report and screen review R1: one plain sentence, the switch agrees) (R1-03)
        assert "onex could not turn on the onex plugin in Claude Code." in flat, flat
        assert "Install or repair the customer asset bundle" not in flat
        assert "Welcome To OmniNode" not in text
        assert "The rest" not in text


async def test_switching_provider_never_lists_models_with_the_previous_providers_key() -> (
    None
):
    list_models, seen = _hosted_listing()
    app = OnexTui(
        root=_root, runner=_Runner([]), load_status=_status, list_models=list_models
    )
    async with app.run_test(size=(120, 50)) as pilot:
        await _open_config(pilot, app)
        screen = app.screen
        screen.query_one("#provider").value = "openrouter"
        await pilot.pause()
        screen.query_one("#key").value = "sk-or-switching"
        await _wait_for_models(pilot)
        seen.clear()
        screen.query_one("#provider").value = "gemini"
        await _wait_for_models(pilot)
        assert screen.query_one("#key").value == ""
        assert [call for call in seen if call[0] == "gemini"] == []
