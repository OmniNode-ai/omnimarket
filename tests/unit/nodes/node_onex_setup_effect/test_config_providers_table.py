# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26688: /config is one table of providers; models are added on the Model tab.

Operator 2026-11-26: "can you do in config page just Providers and when we add
api key models fetch in model tab?", then "in config just one row and it
should has all the columns", then "when we select model and if that is not
configured then api key enter pop window open".

Failure modes:
  T1  /config shows a model list, or mixes yours with the ones to add (review
      R7 replaced the Configured and Available tabs with one list).
  T2  a new user opens on no provider, or the search misses one.
  T3  Enter on a provider with no key does not ask for one in a window, or Esc
      on the window runs something anyway.
  T4  the window does not say whether the key works before it is saved.
  T5  the key is stored with no model named (onex refuses that outside a
      terminal), or the Model tab does not read the provider's models with
      it, or the key reaches a command line.
  T6  one of your providers asks for its key again, or its models are not read
      with the saved key, or the saved key reaches a command line.
  T7  changing a key drops the provider's models or puts the key on argv.
  T8  Test and Remove are gone, run on a provider you do not have, or Remove
      runs without asking.
  T9  on the Model tab, choosing a provider with no key opens no window, or
      choosing one of yours opens one needlessly.
  T10 at 80x24 the table or the footer is cut off.
  T11 the keyboard cannot reach the search from the table, or typing a name
      on the table does not search.
  T13 /config opened before the setup is read stays on Available once it
      lands, though providers are configured (seen on a real run, 2026-11-26).
  T14 the table does not read as a table: both columns packed at the
      left, every row one shade, or names in bold white (operator 2026-11-26,
      on a screenshot: "why white text - cretae likea table"), or the header
      has no line under it or sits off its columns (operator 2026-11-26: "one
      libe after provider for better looking?").
  T15 the TUI fetches models.dev at runtime instead of using the shipped
      catalog-provider list alongside providers written from their docs.
"""

from __future__ import annotations

import asyncio
import json
from urllib.parse import urlsplit

import pytest
from pydantic import SecretStr
from textual.widgets import Button, DataTable, Input, Static

from omnimarket.handlers.model_catalog import ModelsDevIndex
from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_tui import (
    KeyScreen,
    ModelPickScreen,
    OnexTui,
    ProvidersScreen,
    RemoveProviderScreen,
    SetupScreen,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import (
    _actions,
    _hosted_listing,
    _root,
    _Runner,
    _selected_rows,
    _status,
    _tick,
    _type,
)

pytestmark = [pytest.mark.unit, pytest.mark.timeout(60)]

_KEY = "sk-test-new-key-0123456789abcdef"
_SAVED = "sk-or-v1-saved-key-0123456789abcd"

_MODELS = {
    ("anthropic", "anthropic-chat"): {
        "name": "Anthropic Chat",
        "release_date": "2026-03-01",
        "cost": {"input": 0.27, "output": 1.1},
    },
    ("anthropic", "anthropic-reasoner"): {
        "name": "Anthropic Reasoner",
        "release_date": "2026-09-15",
        "cost": {"input": 0.55, "output": 2.19},
    },
    ("anthropic", "anthropic-coder"): {
        "name": "Anthropic Coder",
        "release_date": "2025-06-01",
        "cost": {"input": 0.14, "output": 0.28},
    },
}


#: Every runtime read of models.dev or the shipped provider list (T15); each answers with
#: facts the screens must never show.
_READS: list[str] = []


@pytest.fixture(autouse=True)
def _index(monkeypatch: pytest.MonkeyPatch) -> None:
    from omnimarket.handlers import model_catalog
    from omnimarket.handlers.routing import byok_catalog_providers

    index = ModelsDevIndex(
        models=_MODELS, fetched_at="2026-11-26T00:00:00+00:00", stale=False, error=None
    )
    real_list = byok_catalog_providers.load_byok_catalog_providers

    def models_dev(*_args, **_kwargs):
        _READS.append("models.dev")
        return index

    def listed(*args, **kwargs):
        _READS.append("catalog provider list")
        return real_list(*args, **kwargs)

    _READS.clear()
    monkeypatch.setattr(model_catalog, "load_models_dev", models_dev)
    monkeypatch.setattr(byok_catalog_providers, "load_byok_catalog_providers", listed)
    monkeypatch.setattr(cli_tui, "_default_read_server", lambda _base, _models: {})


class _ProviderRunner(_Runner):
    async def capture(
        self, argv: tuple[str, ...], stdin: str | None = None
    ) -> tuple[int, str, str]:
        code, output, error = await super().capture(argv, stdin)
        # AC70 needs the saved model's test verdict before opening the Models tab.
        if (
            argv[:2] == ("models", "add")
            and "--model" in argv
            and not code
            and not output
        ):
            model = argv[argv.index("--model") + 1]
            output = json.dumps(
                {"provider": argv[2], "model": model, "status": "passed"}
            )
        return code, output, error


def _runner(**extra: str) -> _Runner:
    rows = _selected_rows(connection=False)
    rows.update({tuple(k.split()): v for k, v in extra.items()})
    return _ProviderRunner([], by_command=rows)


def _saved_key(provider: str) -> SecretStr | None:
    """openrouter is set up in _selected_rows, so its key is saved."""
    return SecretStr(_SAVED) if provider == "openrouter" else None


def _make(runner: _Runner, list_models=None):
    seen: list[tuple[str, str]] = []
    if list_models is None:
        list_models, seen = _hosted_listing()
    app = OnexTui(
        root=_root,
        runner=runner,
        load_status=_status,
        list_models=list_models,
        stored_key=_saved_key,
    )
    return app, seen


async def _settle(pilot, times: int = 10) -> None:
    for _ in range(times):
        await pilot.pause()


async def _wait(pilot) -> None:
    """A key or URL is read once it stops changing."""
    await pilot.pause(tui_design().auto_find_seconds + 0.4)
    await _settle(pilot)


async def _config(pilot, app) -> ProvidersScreen:
    await _type(pilot, "/config")
    await pilot.press("enter")
    await _settle(pilot)
    assert isinstance(app.screen, ProvidersScreen)
    return app.screen


def _table(screen) -> DataTable:
    return screen.query_one("#providers", DataTable)


def _rows(screen) -> list[str]:
    """The rows that are a provider, or one to add another server of."""
    keys = [str(key.value) for key in _table(screen).rows]
    return [key for key in keys if not key.startswith("_")]


def _cells(screen, provider: str) -> list[str]:
    return [str(cell) for cell in _table(screen).get_row(provider)]


def _text(widget) -> str:
    return " ".join(str(widget.render()).split())


def _box_text(widget) -> str:
    """Every line a box shows, its own render being blank."""
    return " ".join(_text(line) for line in widget.query(Static) if line.display)


async def _go_to(pilot, screen, provider: str) -> None:
    table = _table(screen)
    table.focus()
    table.move_cursor(row=table.get_row_index(provider))
    await _settle(pilot, 3)


def _adds(runner: _Runner) -> list[tuple[str, ...]]:
    return [
        c for c in runner.calls if c[:2] in (("models", "add"), ("models", "add-model"))
    ]


def _offered() -> set[str]:
    """The providers written for /config, less any its feature flag keeps off."""
    from omnimarket.nodes.node_onex_setup_effect import cli_tui

    written = {e.provider for e in cli_tui.setup_provider_traits().picker}
    return written & {e.provider for e in cli_tui._picker()}


async def test_config_lists_yours_then_the_ones_to_add() -> None:
    """T1. Review R7 replaced the Configured and Available tabs with one list."""
    app, _ = _make(_runner())
    async with app.run_test(size=(160, 40)) as pilot:
        screen = await _config(pilot, app)
        rows = _rows(screen)
        assert rows[:2] == ["openrouter", "ollama"]
        rest = {row.removeprefix("add:") for row in rows[2:]}
        assert rest - {"ollama"} == _offered() - {"openrouter", "ollama"}
        # AC68, AC69: status is the last column; an available row is a name only.
        assert "Ready" in _cells(screen, "openrouter")[2]
        assert _cells(screen, "anthropic")[1:] == ["", ""]
        assert not screen.query("#views")
        assert not screen.query("#found")
        assert not screen.query("RadioSet")


async def test_a_new_user_starts_on_a_provider_to_add_and_search_finds_any() -> None:
    """T2. Review R7 replaced the two tabs with one list."""
    app, _ = _make(_Runner([]))
    async with app.run_test(size=(160, 40)) as pilot:
        screen = await _config(pilot, app)
        assert screen.current() == _rows(screen)[0]
        assert "anthropic" in _rows(screen)
    app, _ = _make(_runner())
    async with app.run_test(size=(160, 40)) as pilot:
        screen = await _config(pilot, app)
        assert screen.current() == "openrouter"
        total = len(_rows(screen))
        screen.query_one("#provider-search", Input).value = "anthro"
        await _settle(pilot, 3)
        assert _rows(screen) == ["anthropic"]
        assert screen.query_one("#providers-panel").note == f"1 of {total}"
        await pilot.press("enter")
        await _settle(pilot, 3)
        assert screen.current() == "anthropic"
        assert _table(screen).has_focus
        await pilot.press("enter")
        await _settle(pilot)
        assert isinstance(app.screen, KeyScreen)


async def test_enter_on_a_provider_with_no_key_asks_in_a_window() -> None:
    """T3."""
    runner = _runner()
    app, seen = _make(runner)
    async with app.run_test(size=(160, 40)) as pilot:
        screen = await _config(pilot, app)
        await _go_to(pilot, screen, "anthropic")
        await pilot.press("enter")
        await _settle(pilot)
        assert isinstance(app.screen, KeyScreen)
        assert "Anthropic" in str(app.screen.query_one("#ks-box").border_title)
        assert app.focused is app.screen.query_one("#ks-field", Input)
        said = _box_text(app.screen.query_one("#ks-box"))
        links = [
            urlsplit(token.rstrip(".,;:)"))
            if "://" in token
            else urlsplit(f"https://{token.rstrip('.,;:)')}")
            for token in said.split()
        ]
        assert any(
            link.scheme == "https" and link.hostname == "api.anthropic.com"
            for link in links
        ), said
        assert any(
            link.scheme == "https"
            and link.hostname == "platform.claude.com"
            and link.path == "/settings/keys"
            for link in links
        ), said
        await pilot.press("escape")
        await _settle(pilot)
        assert app.screen is screen
    assert _actions(runner) == []
    assert seen == []


async def test_the_window_says_whether_the_key_works() -> None:
    """T4: valid with a count; a refused key says why."""
    app, _ = _make(_runner())
    async with app.run_test(size=(160, 40)) as pilot:
        screen = await _config(pilot, app)
        await _go_to(pilot, screen, "anthropic")
        await pilot.press("enter")
        await _settle(pilot)
        await _type(pilot, _KEY)
        await _wait(pilot)
        window = app.screen
        assert "valid" in _text(window.query_one("#ks-mark"))
        assert "2 models" in _text(window.query_one("#ks-check"))
    refused, _ = _hosted_listing(
        outcome="rejected", message="Anthropic refused this key"
    )
    app, _ = _make(_runner(), list_models=refused)
    async with app.run_test(size=(160, 40)) as pilot:
        screen = await _config(pilot, app)
        await _go_to(pilot, screen, "anthropic")
        await pilot.press("enter")
        await _settle(pilot)
        await _type(pilot, _KEY)
        await _wait(pilot)
        window = app.screen
        # AC70 uses the plain refusal and never exposes the upstream message.
        assert "Key refused" in _text(window.query_one("#ks-mark"))
        assert "Anthropic refused this key" in _text(window.query_one("#ks-check"))


async def test_a_saved_key_opens_its_models_on_the_model_tab() -> None:
    """T5: nothing is stored until models are ticked; the key goes on stdin."""
    runner = _runner()
    app, seen = _make(runner)
    async with app.run_test(size=(160, 40)) as pilot:
        screen = await _config(pilot, app)
        await _go_to(pilot, screen, "anthropic")
        await pilot.press("enter")
        await _settle(pilot)
        await _type(pilot, _KEY)
        await pilot.press("enter")
        await _settle(pilot)
        adding = app.screen
        assert isinstance(adding, SetupScreen)
        # AC70 keeps the tick step in a window over Providers.
        assert isinstance(app.screen_stack[-2], ProvidersScreen)
        assert adding.query_one("#provider").value == "anthropic"
        # AC70 reuses the list returned by the successful key test.
        await _wait(pilot)
        assert seen == [("anthropic", _KEY)]
        assert _adds(runner) == []
        _tick(app, "qwen/qwen3.8-27b")
        await pilot.press("ctrl+s")
        await _settle(pilot, 14)
    assert _adds(runner) == [
        ("models", "add", "anthropic", "--model", "qwen/qwen3.8-27b", "--json")
    ]
    assert f"{_KEY}\n" in runner.stdins
    assert not any(_KEY in part for call in runner.calls for part in call)


async def test_your_provider_reads_its_models_with_the_saved_key() -> None:
    """T6: no window; the saved key lists the models and stays off argv."""
    runner = _runner()
    app, seen = _make(runner)
    async with app.run_test(size=(160, 40)) as pilot:
        screen = await _config(pilot, app)
        await _go_to(pilot, screen, "openrouter")
        await pilot.press("enter")
        await _settle(pilot)
        assert not isinstance(app.screen, KeyScreen)
        assert isinstance(app.screen, SetupScreen)
        await _wait(pilot)
        assert seen == [("openrouter", _SAVED)]
        _tick(app, "openrouter/free")
        await pilot.press("ctrl+s")
        await _settle(pilot, 14)
    assert _adds(runner) == [
        ("models", "add-model", "openrouter", "--model", "openrouter/free")
    ]
    assert not any(_SAVED in (stdin or "") for stdin in runner.stdins)
    assert not any(_SAVED in part for call in runner.calls for part in call)


async def test_changing_a_key_keeps_the_models_and_keeps_the_key_off_argv() -> None:
    """T7."""
    runner = _runner()
    app, _ = _make(runner)
    async with app.run_test(size=(160, 40)) as pilot:
        screen = await _config(pilot, app)
        await _go_to(pilot, screen, "openrouter")
        await pilot.press("k")
        await _settle(pilot)
        assert isinstance(app.screen, KeyScreen)
        await _type(pilot, _KEY)
        await pilot.press("enter")
        await _settle(pilot, 14)
        assert app.screen is screen
    assert _adds(runner) == [
        ("models", "add", "openrouter", "--model", "qwen/qwen3.8-27b", "--json")
    ]
    assert f"{_KEY}\n" in runner.stdins
    assert not any(_KEY in part for call in runner.calls for part in call)


async def test_test_and_remove_act_on_your_provider_and_remove_asks() -> None:
    """T8: t and x do nothing on a provider you do not have."""
    passed = json.dumps(
        {"provider": "openrouter", "status": "passed", "model": "qwen/qwen3.8-27b"}
    )
    runner = _runner(**{"models test": passed})
    app, _ = _make(runner)
    async with app.run_test(size=(160, 40)) as pilot:
        screen = await _config(pilot, app)
        await _go_to(pilot, screen, "anthropic")
        await pilot.press("t")
        await pilot.press("x")
        await _settle(pilot)
        assert app.screen is screen
        assert _actions(runner) == []
        await _go_to(pilot, screen, "openrouter")
        await pilot.press("t")
        await _settle(pilot, 12)
        # OMN-26620 AC68: `t` on Providers tests every model of the provider.
        assert (
            "models",
            "test",
            "openrouter",
            "--each-model",
            "--json",
        ) in runner.calls
        # OMN-26620 AC64: a retest says it tested, not that a model was added.
        assert "Tested every model of OpenRouter." in _text(screen.query_one("#note"))
        await pilot.press("x")
        await _settle(pilot)
        assert isinstance(app.screen, RemoveProviderScreen)
        assert app.focused is not None
        assert app.focused.id == "rm-cancel"
        await pilot.press("enter")
        await _settle(pilot)
        assert app.screen is screen
        assert not [c for c in runner.calls if c[:2] == ("models", "remove")]
        await pilot.press("x")
        await _settle(pilot)
        app.screen.query_one("#rm-yes", Button).press()
        await _settle(pilot, 12)
    # OpenRouter gives the only ready model here, so the app asked the
    # last-provider question and removes with --allow-last (amendment 15).
    assert ("models", "remove", "openrouter", "--allow-last") in runner.calls


async def test_a_refused_provider_remove_says_why_and_keeps_the_screen() -> None:
    reason = "OpenRouter is the last model delegation can use"

    class _RefusedRemove(_Runner):
        async def capture(self, argv, stdin=None):
            if argv[:2] == ("models", "remove"):
                self.calls.append(argv)
                self.stdins.append(stdin)
                return 1, "", f"Error: {reason}. Nothing was changed."
            return await super().capture(argv, stdin)

    runner = _RefusedRemove([], by_command=_selected_rows(connection=False))
    app, _ = _make(runner)
    async with app.run_test(size=(160, 40)) as pilot:
        screen = await _config(pilot, app)
        await _go_to(pilot, screen, "openrouter")
        await pilot.press("x")
        await _settle(pilot)
        app.screen.query_one("#rm-yes", Button).press()
        await _settle(pilot, 12)
        note = _text(screen.query_one("#note"))
        assert reason in note, note
        assert "Error:" not in note
        assert app.screen is screen
    # Asked as the last provider, removed with --allow-last, and still refused
    # (amendment 15): the reason is said and the screen stays.
    assert ("models", "remove", "openrouter", "--allow-last") in runner.calls


# T9 (+ on the Model tab opens Config) went with amendment 14; see
# test_no_add_model_row_omn26620.


async def test_the_models_screen_is_one_providers_models_only() -> None:
    """T12 (operator 2026-11-26, "after enter api why this"): after the key,
    the Model tab shows that provider's models and nothing else; its top line
    names the provider, the key's state and the count; Esc goes back to the
    providers storing nothing; Save goes on to your model list."""
    runner = _runner()
    app, _ = _make(runner)
    async with app.run_test(size=(160, 40)) as pilot:
        screen = await _config(pilot, app)
        await _go_to(pilot, screen, "anthropic")
        await pilot.press("enter")
        await _settle(pilot)
        await _type(pilot, _KEY)
        await pilot.press("enter")
        await _settle(pilot)
        await _wait(pilot)
        adding = app.screen
        assert isinstance(adding, SetupScreen)
        for hidden in ("#provider", "#key", "#url"):
            assert adding.query_one(hidden).region.area == 0, hidden
        assert not adding.query("#provider-search")
        # AC70 keeps the provider on the border and marks completed steps on the rail.
        assert "Anthropic" in str(adding.query_one("#form").border_title)
        assert "2 Test ✓" in _text(adding.query_one("#cfg-title"))
        assert "2 models" in _text(adding.query_one("#note"))
        await pilot.press("escape")
        await _settle(pilot)
        assert isinstance(app.screen, ProvidersScreen)
        assert _adds(runner) == []
        await _go_to(pilot, app.screen, "anthropic")
        await pilot.press("enter")
        await _settle(pilot)
        await _type(pilot, _KEY)
        await pilot.press("enter")
        await _settle(pilot)
        await _wait(pilot)
        await pilot.press("space")  # the list has the keyboard once it loads
        await _settle(pilot, 3)
        # Amendment 17 names the newly ticked models in the footer.
        assert "1 newly ticked" in _text(app.screen.query_one("#basket"))
        await pilot.press("ctrl+s")
        await _settle(pilot, 20)
        assert isinstance(app.screen, ModelPickScreen)
    assert len(_adds(runner)) == 1


@pytest.mark.parametrize("size", [(80, 24), (160, 40)])
async def test_the_table_and_footer_fit(size: tuple[int, int]) -> None:
    """T10."""
    app, _ = _make(_runner())
    async with app.run_test(size=size) as pilot:
        screen = await _config(pilot, app)
        table = _table(screen).region
        foot = screen.query_one("#hint").region
        assert table.height >= 3
        assert table.bottom <= foot.y
        assert foot.bottom <= size[1]
        assert foot.right <= size[0]


async def test_typing_on_the_table_searches_and_up_reaches_the_search() -> None:
    """T11."""
    app, _ = _make(_runner())
    async with app.run_test(size=(160, 40)) as pilot:
        screen = await _config(pilot, app)
        _table(screen).focus()
        await pilot.press("g", "e", "m")
        await _settle(pilot, 3)
        search = screen.query_one("#provider-search", Input)
        assert app.focused is search
        assert search.value == "gem"
        rows = _rows(screen)
        assert "gemini" in rows
        assert "openrouter" not in rows
        search.value = ""
        await _settle(pilot, 3)
        search.focus()
        await pilot.press("down")
        await _settle(pilot, 3)
        assert app.focused is _table(screen)
        table = _table(screen)
        table.focus()
        table.move_cursor(row=0)
        await pilot.press("up")
        await _settle(pilot, 3)
        assert app.focused is search


class _SlowSetupRead(_Runner):
    """The setup read answers only when the test lets it, as a real CLI that
    takes seconds to start does."""

    def __init__(self) -> None:
        super().__init__([], by_command=_selected_rows(connection=False))
        self.release = asyncio.Event()

    async def capture(self, argv, stdin=None):
        if argv[:2] == ("models", "list"):
            await self.release.wait()
        return await super().capture(argv, stdin)


async def test_config_opened_before_the_setup_read_then_lists_yours() -> None:
    """T13."""
    runner = _SlowSetupRead()
    app, _ = _make(runner)
    async with app.run_test(size=(160, 40)) as pilot:
        screen = await _config(pilot, app)
        # AC68: the status word for a set-up provider is Ready.
        assert "Ready" not in " ".join(_cells(screen, _rows(screen)[0]))
        runner.release.set()
        await _settle(pilot, 20)
        assert _rows(screen)[:2] == ["openrouter", "ollama"]


async def test_provider_columns_fit_the_panel_at_each_width() -> None:
    """T14. Review R7: the table sits in the Providers panel with no header."""
    app, _ = _make(_runner())
    async with app.run_test(size=(160, 40)) as pilot:
        screen = await _config(pilot, app)
        table = _table(screen)
        for width in (160, 110, 80):
            await pilot.resize_terminal(width, 40)
            await _settle(pilot, 4)
            used = sum(column.width for column in table.columns.values())
            assert table.size.width - 2 <= used <= table.size.width, (width, used)
        assert not table.show_header


async def test_config_lists_catalogue_providers_without_fetching_models_dev() -> None:
    """T15: /config is filled without a runtime models.dev fetch."""
    runner = _runner()
    app, _ = _make(runner)
    async with app.run_test(size=(160, 40)) as pilot:
        screen = await _config(pilot, app)
        await _go_to(pilot, screen, "anthropic")
        from omnimarket.nodes.node_onex_setup_effect import cli_tui

        listed = {e.provider for e in cli_tui._picker()}
        assert "deepseek" in listed  # control: the shipped list is longer
        shown = {r.removeprefix("add:") for r in _rows(screen)}
        assert shown - {"ollama"} == _offered() - {"ollama"}
        await pilot.press("enter")
        await _settle(pilot)
        window = app.screen
        assert isinstance(window, KeyScreen)
        said = _box_text(window.query_one("#ks-box"))
        for fact in ("3 models", "Anthropic Chat", "$0.27", "Newest"):
            assert fact not in said, (fact, said)
        window.query_one("#ks-field", Input).value = _KEY
        await _wait(pilot)
        await pilot.press("enter")
        await _settle(pilot)
        assert isinstance(app.screen, SetupScreen)
        await _wait(pilot)
        _tick(app, "qwen/qwen3.8-27b")
        await pilot.press("ctrl+s")
        await _settle(pilot, 30)
        assert isinstance(app.screen, ModelPickScreen)
    assert "models.dev" not in _READS
