# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""/privacy says what leaves this computer, and one switch keeps it here (OMN-26620 AC220).

A company reads this window before it lets anybody work with onex: a wrong word in it is
worse than none.

Failure modes, listed before the code:

Y1  a task is said to stay here, or in the network, although a model somewhere else, or
    OmniNode Cloud, can get it; or a place is named that gets none
Y2  a place is claimed before the setup is read, or when it could not be read
Y3  the switch says one thing and does another: the rule is not kept, a provider is still
    named, the way back is shut, or a rule for free models only is lost on the way back
Y4  shift+tab, or a choice made earlier, still sends a task to OmniNode Cloud
Y6  nobody says that there is no own model left to do the work
Y7  the rule could not be stored, and the window claims it
Y8  the window does not fit 80x24, its last rows cannot be reached, or its keys do nothing
Y9  a task that is running is said to be stopped, or is stopped
Y10 the folders with past tasks are named wrong, or one of them is not named

(Y5, a provider that is asked all the same, is in tests/e2e/test_only_own_models_omn26620_a32.py,
with the real onex.)
"""

from __future__ import annotations

import ast
import asyncio
import ipaddress
import json
import threading
from pathlib import Path

import pytest
import yaml
from omnibase_infra.cli.receipt_mode import resolve_state_root
from textual.app import App, ComposeResult
from textual.pilot import Pilot
from textual.widgets import Button, Input, Static

from omnimarket.handlers.cli_failure import shown_path
from omnimarket.handlers.delegation_model_scope import (
    model_scope_path,
    read_model_scope,
    write_model_scope,
)
from omnimarket.inference import local_byok_credential_adapter
from omnimarket.nodes.node_event_emit_effect.handlers import handler_event_emit_effect
from omnimarket.nodes.node_onex_setup_effect import cli_shell, tui_base, tui_privacy
from omnimarket.nodes.node_onex_setup_effect.cli_cloud_mode import (
    cloud_saved,
    save_cloud,
)
from omnimarket.nodes.node_onex_setup_effect.cli_shell import SettingRow
from omnimarket.nodes.node_onex_setup_effect.cli_tui import (
    ModelTuiSelection,
    OnexTui,
    PrivacyScreen,
)
from omnimarket.projection import sqlite_database
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    app,
    command,
    model_entry,
    offline,
    screen_text,
    settle,
    start,
    toasts,
    until,
)
from tests.unit.nodes.node_onex_setup_effect.test_conversation_omn26620_a30 import (
    STOPS,
    _app,
    _ask,
    _Models,
    models,
)
from tests.unit.nodes.node_onex_setup_effect.test_tui_cloud_sign_in_omn27629 import (
    _ready,
)

pytestmark = pytest.mark.unit

__all__ = ["models", "offline", "pytestmark"]

SMALL, LARGE = (80, 24), (130, 38)
SIZES = (SMALL, (100, 30), LARGE)
#: An address as homes and offices use them, and one that everybody can reach.
OFFICE = str(ipaddress.IPv4Address((10 << 24) + 9))
OUTSIDE = "1.1.1.1"

HERE = model_entry("here", provider="local", url="http://127.0.0.1:8000")
NETWORK = model_entry("office", provider="local", url=f"http://{OFFICE}:8000")
RENTED = model_entry("rented", provider="local", url=f"http://{OUTSIDE}:8000")
ROUTER = model_entry("some/model")
OPENAI = model_entry("gpt", provider="openai").model_copy(
    update={"provider_label": "OpenAI"}
)

ONLY = "Only my models is on"
MAY = "You can keep every task on models that you run yourself."


@pytest.fixture(autouse=True)
def own_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """An empty home, whose past tasks are where onex keeps them."""
    folder = tmp_path / "home"
    folder.mkdir()
    monkeypatch.setenv("HOME", str(folder))
    monkeypatch.setenv("ONEX_ENV", "prod")
    for name in (
        "ONEX_ENVIRONMENTS_FILE",
        "ONEX_EMIT_EFFECT_SPOOL_DIR",
        "ONEX_EMIT_EFFECT_SPOOL_ONLY",
        "KAFKA_BOOTSTRAP_SERVERS",
        "XDG_RUNTIME_DIR",
        "BIFROST_CONTRACT_PATH",
        "BIFROST_OVERLAY_PATH",
        "BIFROST_LOCAL_CODER_ENDPOINT_URL",
        "BIFROST_CLOUD_GLM_ENDPOINT_URL",
    ):
        monkeypatch.delenv(name, raising=False)
    store = folder / ".omninode" / "delegation" / "delegation.sqlite"
    monkeypatch.setattr(sqlite_database, "_DEFAULT_EVIDENCE_DB_PATH", store)
    # The repository's own set-up moves this one to a folder that all tests share.
    monkeypatch.setattr(
        local_byok_credential_adapter, "default_evidence_db_path", lambda: store
    )
    return folder


def _with(*entries: object, **more: object) -> OnexTui:
    chosen = ModelTuiSelection(entries=entries, **more)
    return app(chosen=lambda: chosen, signed_in=False)


def _row(made: OnexTui, name: str) -> str:
    said = made.screen.query_one(f"#p{name}", SettingRow).render_text()
    return " ".join(said.split())


def _state(made: OnexTui) -> str:
    return " ".join(str(made.screen.query_one("#pstate").render()).split())


def _button(made: OnexTui) -> str:
    return str(made.screen.query_one("#privacy-only", Button).label)


async def _open(pilot: Pilot[int], made: OnexTui) -> None:
    """/privacy as it is typed, once it has read the setup."""
    await start(pilot)
    await command(pilot, "privacy")
    assert isinstance(made.screen, PrivacyScreen)
    assert await until(pilot, lambda: "Reading" not in _row(made, "tasks"))
    await settle(pilot, 2)


async def _press(pilot: Pilot[int], made: OnexTui) -> None:
    """Enter on the button. Within 0.2 s of the press before, no button of Textual takes
    another one."""
    button = made.screen.query_one("#privacy-only", Button)
    assert await until(pilot, lambda: not button.has_class("-active"))
    await pilot.press("enter")


@pytest.mark.parametrize(
    ("entries", "said"),
    [
        ((HERE,), "Tasks Stay on this computer"),
        ((NETWORK,), "Tasks Stay in your network"),
        ((HERE, NETWORK), "Tasks Stay in your network"),
        ((ROUTER,), "Tasks Can go to OpenRouter"),
        ((HERE, ROUTER), "Tasks Can go to OpenRouter"),
        ((ROUTER, OPENAI), "Tasks Can go to OpenRouter and OpenAI"),
        (
            (ROUTER, OPENAI, NETWORK),
            "Tasks Can go to OpenRouter, OpenAI and your network",
        ),
        # Added by its address as an own server, and all the same not in this network.
        ((HERE, RENTED), f"Tasks Can go to {OUTSIDE}"),
    ],
)
async def test_ac220_the_window_names_every_place_a_task_can_go(
    entries: tuple[object, ...], said: str
) -> None:
    """Y1."""
    made = _with(*entries)
    async with made.run_test(size=LARGE) as pilot:
        await _open(pilot, made)
        assert _row(made, "tasks") == said
        assert "OmniNode" not in _row(made, "tasks")


async def test_ac220_a_provider_that_is_an_address_is_named_by_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Y1: "OpenAI-Compatible" says nothing about where a task goes."""
    from omnimarket.handlers import openai_compatible_endpoint

    monkeypatch.setattr(
        openai_compatible_endpoint,
        "stored_base_url",
        lambda provider, **_: (
            f"https://{OUTSIDE}/v1" if provider == "openai_compatible" else None
        ),
    )
    made = _with(model_entry("theirs", provider="openai_compatible"))
    async with made.run_test(size=LARGE) as pilot:
        await _open(pilot, made)
        assert _row(made, "tasks") == f"Tasks Can go to {OUTSIDE}"


def _written(own_home: Path, *rows: dict[str, object]) -> None:
    """Models in the settings file, as a person writes them."""
    file = own_home / ".omninode" / "delegation" / "bifrost_overrides.yaml"
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(yaml.safe_dump({"backends": list(rows)}))


def _entry(
    name: str, host: str, tier: str = "local", **more: object
) -> dict[str, object]:
    return {
        "backend_id": name,
        "provider": "local",
        "endpoint_url": f"http://{host}:8000/v1/chat/completions",
        "model_name": f"{name}-model",
        "tier": tier,
        "timeout_ms": 60000,
        "max_tokens": 2048,
        "capabilities": ["code_generation"],
        "secret_ref": None,
        **more,
    }


KEPT = HERE.model_copy(
    update={"kept_in": "~/.omninode/delegation/bifrost_overrides.yaml"}
)


@pytest.mark.parametrize(
    ("rows", "said"),
    [
        ((_entry("mine", "127.0.0.1"),), "Tasks Stay on this computer"),
        # A run asks these as well, and `onex models list` does not name them.
        (
            (_entry("mine", "127.0.0.1"), _entry("rented", OUTSIDE, "cheap_cloud")),
            f"Tasks Can go to {OUTSIDE}",
        ),
        # Asked only when it is named.
        (
            (
                _entry("mine", "127.0.0.1"),
                _entry("rented", OUTSIDE, "cheap_cloud", explicit_pin_only=True),
            ),
            "Tasks Stay on this computer",
        ),
        # Its key is not there, so nothing can be sent to it.
        (
            (
                _entry("mine", "127.0.0.1"),
                _entry(
                    "rented", OUTSIDE, "cheap_cloud", secret_ref="llm.rented.api_key"
                ),
            ),
            "Tasks Stay on this computer",
        ),
    ],
)
async def test_ac220_models_written_by_hand_are_read_from_their_file(
    own_home: Path, rows: tuple[dict[str, object], ...], said: str
) -> None:
    """Y1."""
    _written(own_home, *rows)
    made = _with(KEPT)
    async with made.run_test(size=LARGE) as pilot:
        await _open(pilot, made)
        assert _row(made, "tasks") == said


async def test_ac220_the_file_says_nothing_while_models_were_added_in_onex(
    own_home: Path,
) -> None:
    """Y1: then a run does not ask it."""
    _written(own_home, _entry("rented", OUTSIDE, "cheap_cloud"))
    made = _with(HERE)
    async with made.run_test(size=LARGE) as pilot:
        await _open(pilot, made)
        assert _row(made, "tasks") == "Tasks Stay on this computer"


async def test_ac220_an_address_of_the_environment_is_named(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Y1: with it a run asks a model that nobody added."""
    monkeypatch.setenv(
        "BIFROST_LOCAL_CODER_ENDPOINT_URL", f"http://{OFFICE}:8000/v1/chat/completions"
    )
    made = _with()
    async with made.run_test(size=LARGE) as pilot:
        await _open(pilot, made)
        assert _row(made, "tasks") == "Tasks Stay in your network"


async def test_ac220_a_connection_with_a_key_is_a_provider_and_one_without_is_own() -> (
    None
):
    """Y3: the rule lets only the second through. onex reads both as a server that was
    added by its address."""
    keyed = model_entry("theirs", provider="openai_compatible").model_copy(
        update={
            "server_url": f"https://{OUTSIDE}/v1",
            "connection_id": "rented",
            "deployment": tui_base._deployment("openai_compatible"),
        }
    )
    mine = NETWORK.model_copy(update={"connection_id": "office"})
    made = _with(keyed, mine)
    async with made.run_test(size=LARGE) as pilot:
        await _open(pilot, made)
        assert _row(made, "tasks") == f"Tasks Can go to {OUTSIDE} and your network"
        await _press(pilot, made)
        assert await until(pilot, lambda: ONLY in _state(made))
        assert _row(made, "tasks") == "Tasks Stay in your network"


async def test_ac220_with_no_model_nothing_is_claimed() -> None:
    """Y1, Y2, Y6."""
    made = _with()
    async with made.run_test(size=LARGE) as pilot:
        await _open(pilot, made)
        said = _row(made, "tasks")
        assert said == "Tasks No model is set up yet. Add one on Providers (/config)"


async def test_ac220_nothing_is_claimed_before_the_setup_is_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Y2."""
    read = asyncio.Event()
    made = _with(ROUTER)
    before = made.load_selection

    async def slow() -> ModelTuiSelection:
        await read.wait()
        return await before()

    async with made.run_test(size=LARGE) as pilot:
        await start(pilot)
        monkeypatch.setattr(made, "load_selection", slow)
        await command(pilot, "privacy")
        assert _row(made, "tasks") == "Tasks Reading your models…"
        read.set()
        assert await until(pilot, lambda: "OpenRouter" in _row(made, "tasks"))


@pytest.mark.parametrize("way", ["in part", "not at all"])
async def test_ac220_a_setup_that_cannot_be_read_is_said(
    way: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Y2."""
    made = _with(HERE, complete=False)
    async with made.run_test(size=LARGE) as pilot:
        await start(pilot)
        if way == "not at all":

            async def broken() -> ModelTuiSelection:
                raise RuntimeError("models list could not be read")

            monkeypatch.setattr(made, "load_selection", broken)
        await command(pilot, "privacy")
        assert await until(pilot, lambda: "Reading" not in _row(made, "tasks"))
        said = _row(made, "tasks")
        assert "could not be read" in said
        assert "Stay" not in said


async def test_ac220_one_press_keeps_every_task_on_own_models_and_one_more_ends_it() -> (
    None
):
    """Y3."""
    made = _with(HERE, ROUTER)
    async with made.run_test(size=LARGE, notifications=True) as pilot:
        await _open(pilot, made)
        assert (_state(made), _button(made)) == (MAY, "Use only my models")
        await _press(pilot, made)
        assert await until(pilot, lambda: ONLY in _state(made))
        assert read_model_scope() == "local"
        assert _row(made, "tasks") == "Tasks Stay on this computer"
        assert _button(made) == "Allow cloud models again"
        assert "Only your own models get a task now" in " ".join(toasts(made))
        await _press(pilot, made)
        assert await until(pilot, lambda: _state(made) == MAY)
        assert read_model_scope() is None
        assert _row(made, "tasks") == "Tasks Can go to OpenRouter"


async def test_ac220_the_new_words_of_the_button_are_drawn_in_full(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Y3: on a busy machine the page is laid out while the rule is being kept, after the
    button stopped showing that it was pressed. The longer words still get their room."""
    keep = tui_privacy._keep_to_own_models
    go_on = threading.Event()

    def held(on_: bool) -> str | None:
        go_on.wait(30)
        return keep(on_)

    monkeypatch.setattr(tui_privacy, "_keep_to_own_models", held)
    made = _with(HERE, ROUTER)
    async with made.run_test(size=LARGE) as pilot:
        await _open(pilot, made)
        button = made.screen.query_one("#privacy-only", Button)
        await _press(pilot, made)
        assert await until(pilot, lambda: not button.has_class("-active"))
        made.screen.query_one("#pstate", Static).refresh(layout=True)
        await settle(pilot, 2)
        go_on.set()
        assert await until(pilot, lambda: ONLY in _state(made))
        await settle(pilot, 2)
        assert "Allow cloud models again" in screen_text(made)


async def test_ac220_the_switch_is_as_it_was_left() -> None:
    """Y3: also when it was set with ``onex models only local``."""
    write_model_scope("local")
    made = _with(NETWORK, ROUTER)
    async with made.run_test(size=LARGE) as pilot:
        await _open(pilot, made)
        assert ONLY in _state(made)
        assert _row(made, "tasks") == "Tasks Stay in your network"


async def test_ac220_a_rule_for_free_models_comes_back() -> None:
    """Y3: without it the models that cost money would get tasks again."""
    write_model_scope("free")
    made = _with(HERE, ROUTER)
    async with made.run_test(size=LARGE) as pilot:
        await _open(pilot, made)
        assert "Only free models get a task" in _state(made)
        await _press(pilot, made)
        assert await until(pilot, lambda: ONLY in _state(made))
        assert read_model_scope() == "local"
        await pilot.press("escape")
        await command(pilot, "privacy")
        await _press(pilot, made)
        assert await until(pilot, lambda: ONLY not in _state(made))
        assert read_model_scope() == "free"


async def test_ac220_someone_signed_in_reads_of_the_cloud_only_while_it_is_on(
    own_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Y1, Y4: to be signed in sends nothing; the switch ends the cloud for both the onex
    TUI and Claude Code, and shift+tab does not bring it back."""
    monkeypatch.setenv("ONEX_ENV", "dev")
    _ready(own_home)
    made = _with(HERE)
    async with made.run_test(size=LARGE, notifications=True) as pilot:
        await _open(pilot, made)
        assert _row(made, "tasks") == "Tasks Stay on this computer"
        await pilot.press("escape", "shift+tab")
        assert cloud_saved()
        await command(pilot, "privacy")
        assert await until(pilot, lambda: "Reading" not in _row(made, "tasks"))
        assert _row(made, "tasks") == "Tasks Can go to OmniNode Cloud (DEV)"
        await _press(pilot, made)
        assert await until(pilot, lambda: ONLY in _state(made))
        assert _row(made, "tasks") == "Tasks Stay on this computer"
        assert not cloud_saved()
        await pilot.press("escape", "shift+tab")
        await settle(pilot)
        assert not cloud_saved()
        assert "/privacy" in " ".join(" ".join(toasts(made)).replace("▌", " ").split())
        assert "Cloud" not in str(made.query_one("#status").render())


async def test_ac220_a_cloud_choice_made_earlier_does_not_go_round_the_rule(
    own_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Y4."""
    monkeypatch.setenv("ONEX_ENV", "dev")
    _ready(own_home)
    save_cloud(True)
    write_model_scope("local")
    made = _with(HERE)
    async with made.run_test(size=LARGE) as pilot:
        await start(pilot)
        assert "Cloud" not in str(made.query_one("#status").render())
        await _open(pilot, made)
        assert _row(made, "tasks") == "Tasks Stay on this computer"


async def test_ac220_without_an_own_model_the_window_and_the_task_say_so() -> None:
    """Y6."""
    made = _with(ROUTER)
    async with made.run_test(size=LARGE) as pilot:
        await _open(pilot, made)
        await _press(pilot, made)
        assert await until(pilot, lambda: ONLY in _state(made))
        assert "you have no model of your own" in _state(made)
        assert "/config" in _state(made)
        assert "Can go" not in _row(made, "tasks")


REFUSED = (
    "Error: MODEL_SCOPE_LEAVES_NO_MODEL: your rule is local models only, and no model you "
    "set up satisfies it (skipped: gpt on byok-openai). Add one that does (onex models add "
    "local --url <base url> --model <name>), or remove the rule with: onex models only --clear"
)


async def test_ac220_a_task_that_no_own_model_can_do_says_what_to_do(
    models: _Models, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Y6: in the words of the onex TUI, not of a program."""

    async def refused(
        argv: tuple[str, ...], stdin: object = None
    ) -> tuple[int, str, str]:
        if argv[:1] == ("delegate",):
            return 1, "", REFUSED
        return await _Models.capture(models, argv, stdin)

    monkeypatch.setattr(models, "capture", refused)
    made = _app(models)
    async with made.run_test(size=LARGE) as pilot:
        await settle(pilot, 6)
        await _ask(pilot, "hello", lambda: "did not run" in screen_text(made))
        said = " ".join(screen_text(made).split())
        assert "own models" in said
        assert "/config" in said
        assert "/privacy" in said
        for internal in ("MODEL_SCOPE", "byok", "onex models"):
            assert internal not in said


async def test_ac220_a_rule_that_cannot_be_kept_is_not_claimed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Y7."""
    made = _with(HERE, ROUTER)
    async with made.run_test(size=LARGE, notifications=True) as pilot:
        await _open(pilot, made)
        # A file stands where the folder of the rule has to be.
        folder = model_scope_path().parent
        folder.parent.mkdir(parents=True, exist_ok=True)
        folder.write_text("in the way")
        await _press(pilot, made)
        assert await until(pilot, lambda: bool(toasts(made, "error")))
        said = " ".join(" ".join(toasts(made, "error")).replace("▌", " ").split())
        assert "nothing has changed" in said
        assert _state(made) == MAY
        assert _row(made, "tasks") == "Tasks Can go to OpenRouter"


@pytest.mark.parametrize("size", SIZES)
async def test_ac220_the_whole_window_is_on_the_screen(size: tuple[int, int]) -> None:
    """Y8."""
    made = _with(HERE, NETWORK, ROUTER, OPENAI)
    async with made.run_test(size=size) as pilot:
        await _open(pilot, made)
        shown = screen_text(made)
        for words in (
            "What leaves this computer",
            "Tasks",
            "Can go to OpenRouter",
            "Files",
            "Never .env files",
            "Keys",
            "own provider",
            "History",
            "~/.omninode/delegation",
            "Updates",
            "pypi.org",
            "Use only my models",
            "enter switch · esc back · ? keys",
        ):
            assert words in shown, f"{words!r} is not on the screen at {size}:\n{shown}"
        assert "Keys Stay here, readable only by you." in _row(made, "keys")
        await pilot.press("question_mark")
        await settle(pilot, 4)
        assert "Keys · Privacy" in screen_text(made)
        assert "press the button" in screen_text(made)
        await pilot.press("escape", "escape")
        await settle(pilot, 4)
        assert len(made.screen_stack) == 1


async def test_ac220_a_running_task_goes_on_and_the_window_says_so(
    models: _Models,
) -> None:
    """Y9."""
    made = _app(models)
    async with made.run_test(size=LARGE, notifications=True) as pilot:
        await settle(pilot, 6)
        await _ask(pilot, STOPS, lambda: bool(models.sent))
        assert made.busy()
        await command(pilot, "privacy")
        assert await until(pilot, lambda: isinstance(made.screen, PrivacyScreen))
        await _press(pilot, made)
        assert await until(pilot, lambda: ONLY in _state(made))
        said = " ".join(" ".join(toasts(made)).replace("▌", " ").split())
        assert "The running task goes on as it began" in said
        assert made.busy()


async def test_ac220_every_place_of_a_past_task_is_named(
    monkeypatch: pytest.MonkeyPatch, own_home: Path
) -> None:
    """Y10. A folder that somebody named for the events keeps the rights it has, so
    nothing is said about who may read it. ``onex delegate`` belongs to another package
    and keeps the files of each run in a folder of its own."""
    events = handler_event_emit_effect.event_folder()[0]
    monkeypatch.delenv("ONEX_STATE_DIR", raising=False)
    assert shown_path(resolve_state_root()) == "~/.onex_state"
    made = _with(HERE)
    async with made.run_test(size=LARGE) as pilot:
        await _open(pilot, made)
        assert _row(made, "history") == (
            f"History Stays here, in ~/.omninode/delegation, ~/.onex_state and {events}, "
            "readable only by you."
        )
        await pilot.press("escape")
        (own_home / ".onex" / "cloud-runs").mkdir(parents=True)
        monkeypatch.setenv("ONEX_EMIT_EFFECT_SPOOL_DIR", "/srv/events")
        monkeypatch.setenv("ONEX_STATE_DIR", "/srv/runs")
        assert str(resolve_state_root()) == "/srv/runs"
        await command(pilot, "privacy")
        assert await until(pilot, lambda: "/srv/events" in _row(made, "history"))
        assert _row(made, "history") == (
            "History Stays here, in ~/.omninode/delegation, /srv/runs and "
            "~/.onex/cloud-runs, readable only by you. Each task's events are also kept "
            "in /srv/events. OmniNode keeps the tasks sent to its cloud."
        )


async def test_ac220_a_message_server_that_gets_the_events_is_named(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Y10: a team that runs its own OmniNode sends each task's events there."""
    monkeypatch.setenv("KAFKA_BOOTSTRAP_SERVERS", "queue.example.com:9092")
    made = _with(HERE)
    async with made.run_test(size=LARGE) as pilot:
        await _open(pilot, made)
        assert "queue.example.com:9092" in _row(made, "history")
        monkeypatch.setenv("ONEX_EMIT_EFFECT_SPOOL_ONLY", "1")
        await pilot.press("escape")
        await command(pilot, "privacy")
        assert await until(pilot, lambda: "Reading" not in _row(made, "tasks"))
        assert "queue.example.com" not in _row(made, "history")


async def test_ac220_the_menu_opens_from_the_window_and_leads_back_to_it() -> None:
    """Y8: ctrl+p does here what it does on every page and in Settings."""
    made = _with(HERE)
    async with made.run_test(size=SMALL) as pilot:
        await _open(pilot, made)
        await pilot.press("ctrl+p")
        menu = made._main().query_one("#palette")
        assert await until(pilot, lambda: menu.display)
        assert not isinstance(made.screen, PrivacyScreen)
        await pilot.press("escape")
        assert await until(pilot, lambda: isinstance(made.screen, PrivacyScreen))
        assert not menu.display
        assert made._main().query_one("#prompt", Input).value == ""


def test_ac220_the_rule_is_one_line_that_onex_reads(own_home: Path) -> None:
    """Y3: the switch and ``onex models only`` keep one record."""
    write_model_scope("local")
    assert json.loads(model_scope_path().read_text())["only"] == "local"
    assert model_scope_path().is_relative_to(own_home)


# A button that changes its words is as wide as the new words (OMN-19684). Textual's
# ``Button.label`` repaints only, so a button that is as wide as its words keeps the old
# width and cuts longer words off.

SHORT = "Turn it on"
LONG = "Turn it off again and keep it off"


class _OneButton(App[None]):
    CSS = "Button { width: auto; }"

    def compose(self) -> ComposeResult:
        yield Button(SHORT)


async def test_the_button_grows_with_its_words() -> None:
    app = _OneButton()
    async with app.run_test(size=(80, 10)) as pilot:
        button = app.query_one(Button)
        assert button.size.width < len(LONG)
        cli_shell.set_button_words(button, LONG)
        await pilot.pause()
        assert button.size.width >= len(LONG)


def _unlaid_labels(source: str) -> list[int]:
    """Lines that set ``x.label`` in a function that never calls ``x.refresh(layout=True)``."""
    lines: list[int] = []
    for function in ast.walk(ast.parse(source)):
        if not isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        nodes = list(ast.walk(function))
        laid = {
            ast.dump(node.func.value)
            for node in nodes
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "refresh"
            and any(word.arg == "layout" for word in node.keywords)
        }
        lines.extend(
            target.lineno
            for node in nodes
            if isinstance(node, ast.Assign)
            for target in node.targets
            if isinstance(target, ast.Attribute)
            and target.attr == "label"
            # The load context of the refresh call, to compare like with like.
            and ast.dump(target.value) not in laid
        )
    return lines


def test_no_screen_sets_a_button_label_without_a_new_layout() -> None:
    package = Path(cli_shell.__file__).parent
    found = [
        f"{path.name}:{line}"
        for path in sorted(package.glob("*.py"))
        for line in _unlaid_labels(path.read_text(encoding="utf-8"))
    ]
    assert found == []
