# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The Providers page offers the model servers on this computer (OMN-26620 AC190).

Failure modes, listed before the code:

P1  a server that answers is not on the page, or nothing says it is on this computer
P2  Enter on it does not open its models, or something is stored before Save
P3  a server a model was already added from is offered again
P4  the servers found push the ten providers out of a small window
P5  the page waits for the servers before it shows anything
P6  the bar leaves the row a person moved it to when the answer lands
P7  searching "ollama" with Ollama stopped finds nothing at all
P8  Enter does nothing on a server that has no model yet
P9  a server started after the page opened never shows
P10 the keys for a provider of yours (test, remove, change key) act on a found server
P11 a search leaves the servers it does not name on the list
P12 the bar is not on the server found when the answer lands on a page that stands:
    Enter then asks for some provider's key
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from typing import Any

import pytest
from textual.pilot import Pilot

from omnimarket.models.model_local_server import ModelFoundServer
from omnimarket.nodes.node_model_setup_effect.handlers import local_server_search
from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_tui import ModelTuiSelection, OnexTui
from omnimarket.nodes.node_onex_setup_effect.models.model_setup_provider_traits import (
    setup_provider_traits,
)
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    LOCAL_URL,
    Backend,
    app,
    command,
    offline,
    one,
    replies,
    screen_lines,
    selection,
    settle,
    start,
    text_in,
    until,
)

pytestmark = pytest.mark.unit

__all__ = ["offline", "pytestmark"]

SMALL, LARGE = (80, 24), (130, 38)
TEN = {p.label for p in setup_provider_traits().offered()}
OLLAMA = ModelFoundServer(
    name="Ollama",
    base_url="http://127.0.0.1:11434",
    models=("house-model:8b", "house-model:4b"),
)
STUDIO = ModelFoundServer(
    name="LM Studio", base_url="http://127.0.0.1:1234", models=("desk-model",)
)
EMPTY = OLLAMA.model_copy(update={"models": ()})
FOUR = (
    OLLAMA,
    STUDIO,
    ModelFoundServer(name="llama.cpp", base_url="http://127.0.0.1:8080", models=("a",)),
    ModelFoundServer(name="vLLM", base_url="http://127.0.0.1:8001", models=("b",)),
)


@pytest.fixture(autouse=True)
def _signed_in(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli_tui, "sign_in_required", lambda: False)


@pytest.fixture
def answers(monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    """What onex finds on this computer from now on."""

    def put(*found: ModelFoundServer) -> None:
        monkeypatch.setattr(
            local_server_search, "find_local_servers", lambda **_: found
        )

    put()
    return put


async def _open(pilot: Pilot[int]) -> None:
    await start(pilot)
    await command(pilot, "config")
    await settle(pilot, 12)


def _names(the_app: OnexTui) -> list[str]:
    """The first column of the list as drawn, top to bottom."""
    drawn = text_in(the_app, one(the_app, "#providers")).splitlines()
    names = (line.replace("▌", " ").strip().split("  ")[0].strip() for line in drawn)
    return [name for name in names if name]


def _row(the_app: OnexTui, name: str) -> str:
    drawn = text_in(the_app, one(the_app, "#providers")).splitlines()
    [row] = [line for line in drawn if line.replace("▌", " ").strip().startswith(name)]
    return " ".join(row.split())


def _details(the_app: OnexTui) -> str:
    drawn = text_in(the_app, one(the_app, "#details-panel"))
    return " ".join(drawn.replace("│", " ").split())


async def _shown(pilot: Pilot[int], name: str) -> None:
    assert await until(pilot, lambda: name in _names(pilot.app)), _names(pilot.app)


@pytest.mark.parametrize("size", [SMALL, LARGE], ids=["80x24", "130x38"])
async def test_ac190_a_server_found_is_first_among_the_ones_to_add(
    size: tuple[int, int], answers: Callable[..., None]
) -> None:
    """P1: named, on this computer, how many models, and what Enter does."""
    answers(OLLAMA, STUDIO)
    the_app = app(chosen=ModelTuiSelection)
    async with the_app.run_test(size=size) as pilot:
        await _open(pilot)
        await _shown(pilot, "Ollama")
        names = _names(the_app)
        at = names.index("AVAILABLE TO ADD")
        assert names[at + 1 : at + 3] == ["Ollama", "LM Studio"], names
        # Nothing is set up, so the bar starts on it: Enter is all it takes.
        assert "2 models" in _row(the_app, "Ollama")
        assert "enter to pick models" in _row(the_app, "▌Ollama".lstrip("▌"))
        assert "1 model" in _row(the_app, "LM Studio")
        assert "on this computer" in _row(the_app, "LM Studio")
        assert "Ollama" in _details(the_app)
        assert "no key" in _details(the_app)
        assert "enter" in screen_lines(the_app)[-1] + " ".join(screen_lines(the_app))


async def test_ac190_the_details_name_the_address_and_every_model(
    answers: Callable[..., None],
) -> None:
    """P1: what would be added, before anything is."""
    answers(OLLAMA)
    the_app = app(chosen=ModelTuiSelection)
    async with the_app.run_test(size=LARGE) as pilot:
        await _open(pilot)
        await _shown(pilot, "Ollama")
        said = _details(the_app)
    for words in (OLLAMA.base_url, *OLLAMA.models, "on this computer"):
        assert words in said, said


@pytest.mark.parametrize("count", [1, 2, 3, 4])
@pytest.mark.parametrize("have", [ModelTuiSelection, selection], ids=["none", "some"])
async def test_ac190_the_ten_providers_stay_on_a_small_screen(
    have: Callable[[], ModelTuiSelection], count: int, answers: Callable[..., None]
) -> None:
    """P4: at 80x24, with every server found, and what is said of the chosen one."""
    found = FOUR[:count]
    answers(*found)
    the_app = app(chosen=have)
    async with the_app.run_test(size=SMALL) as pilot:
        await _open(pilot)
        await _shown(pilot, "Ollama")
        everything = TEN | {server.name for server in found}
        for _ in range(9 + count):  # none leaves the screen as the bar moves down
            assert everything <= set(_names(the_app)), sorted(
                everything - set(_names(the_app))
            )
            [chosen] = [line for line in screen_lines(the_app) if "▌" in line]
            inside = text_in(the_app, one(the_app, "#details-panel")).splitlines()[1:-1]
            assert inside[0].strip(" │"), chosen
            await pilot.press("down")
            await settle(pilot, 3)


async def test_ac190_enter_opens_its_models_and_stores_nothing(
    answers: Callable[..., None], monkeypatch: pytest.MonkeyPatch
) -> None:
    """P2: the models to tick are the server's own; only Save adds one."""
    asked: list[str] = []

    def list_rows(base: str, *_: Any, **__: Any) -> tuple[tuple[str, ...], None]:
        asked.append(base)
        return OLLAMA.models, None

    monkeypatch.setattr(
        "omnimarket.nodes.node_model_setup_effect.handlers.handler_model_setup"
        ".local_server_models",
        list_rows,
    )
    answers(OLLAMA)
    backend = Backend()
    the_app = app(backend, chosen=ModelTuiSelection)
    async with the_app.run_test(size=LARGE) as pilot:
        await _open(pilot)
        await _shown(pilot, "Ollama")
        await pilot.press("enter")
        await until(
            pilot, lambda: type(the_app.screen).__name__ == "ProviderModelsScreen"
        )
        await settle(pilot, 12)
        assert type(the_app.screen).__name__ == "ProviderModelsScreen"
        assert one(the_app, "#url").value == OLLAMA.base_url
        added = [call for call in backend.calls if call[:2] == ("models", "add")]
        assert added == []


async def test_ac190_a_server_a_model_was_added_from_is_not_offered(
    answers: Callable[..., None],
) -> None:
    """P3: the sample has one model from ``LOCAL_URL``; another server still shows."""
    answers(ModelFoundServer(name="vLLM", base_url=LOCAL_URL, models=("m-1",)), OLLAMA)
    the_app = app(chosen=selection)
    async with the_app.run_test(size=LARGE) as pilot:
        await _open(pilot)
        await _shown(pilot, "Ollama")
        assert "vLLM" not in _names(the_app)


async def test_ac190_the_page_shows_before_the_servers_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P5, P6: and the bar stays on the row it was moved to."""
    answered = threading.Event()

    def slow(**_: Any) -> tuple[ModelFoundServer, ...]:
        answered.wait(20)
        return (OLLAMA,)

    monkeypatch.setattr(local_server_search, "find_local_servers", slow)
    the_app = app(chosen=ModelTuiSelection)
    async with the_app.run_test(size=LARGE) as pilot:
        await _open(pilot)
        try:
            assert set(_names(the_app)) >= TEN
            assert "Ollama" not in _names(the_app)
            await pilot.press("down", "down")
            await settle(pilot, 4)
            was = the_app.screen.current()
        finally:
            answered.set()
        await _shown(pilot, "Ollama")
        assert the_app.screen.current() == was


@pytest.mark.parametrize("size", [SMALL, LARGE], ids=["80x24", "130x38"])
async def test_ac190_the_bar_goes_to_a_server_that_answers_late(
    size: tuple[int, int], monkeypatch: pytest.MonkeyPatch
) -> None:
    """P12: a real server answers after the page was drawn."""
    answered = threading.Event()

    def slow(**_: Any) -> tuple[ModelFoundServer, ...]:
        answered.wait(20)
        return (OLLAMA,)

    monkeypatch.setattr(local_server_search, "find_local_servers", slow)
    the_app = app(chosen=ModelTuiSelection)
    async with the_app.run_test(size=size) as pilot:
        try:
            await _open(pilot)
        finally:
            answered.set()
        await _shown(pilot, "Ollama")
        await settle(pilot, 12)
        [chosen] = [line for line in screen_lines(the_app) if "▌" in line]
        assert "Ollama" in chosen, chosen
        assert "Ollama answers on this computer" in _details(the_app)
        assert "Nothing is added until you pick a model." in _details(the_app)


@pytest.mark.parametrize("typed", ["ollama", "lmstudio", "llama.cpp", "vllm"])
async def test_ac190_a_stopped_server_is_found_by_its_name(
    typed: str, answers: Callable[..., None]
) -> None:
    """P7: it is a Local Provider, by its address; no other row is left."""
    the_app = app(chosen=ModelTuiSelection)
    async with the_app.run_test(size=LARGE) as pilot:
        await _open(pilot)
        await pilot.press(*typed)
        await settle(pilot, 6)
        names = _names(the_app)
    assert "Local Provider" in names, names
    assert len(names) == 2, names  # and the heading


async def test_ac190_a_search_narrows_the_servers_found(
    answers: Callable[..., None],
) -> None:
    """P11: and the row that adds one by its address stays, as it names every server."""
    answers(OLLAMA, STUDIO)
    the_app = app(chosen=ModelTuiSelection)
    async with the_app.run_test(size=LARGE) as pilot:
        await _open(pilot)
        await _shown(pilot, "Ollama")
        await _shown(pilot, "LM Studio")
        await pilot.press(*"studio")
        await settle(pilot, 6)
        assert _names(the_app) == ["AVAILABLE TO ADD", "LM Studio", "Local Provider"]


async def test_ac190_enter_looks_again_at_a_server_with_no_model(
    answers: Callable[..., None],
) -> None:
    """P8: Ollama before its first model, then after one is pulled."""
    answers(EMPTY)
    the_app = app(chosen=ModelTuiSelection)
    async with the_app.run_test(size=LARGE) as pilot:
        await _open(pilot)
        await _shown(pilot, "Ollama")
        assert "no models yet" in _details(the_app)
        assert "enter to look again" in _row(the_app, "Ollama")
        answers(OLLAMA)
        await pilot.press("enter")
        assert await until(pilot, lambda: "2 models" in _row(the_app, "Ollama"))
        assert type(the_app.screen).__name__ == "ProvidersScreen"


async def test_ac190_refresh_finds_a_server_started_later(
    answers: Callable[..., None],
) -> None:
    """P9: and one that stopped goes."""
    the_app = app(chosen=ModelTuiSelection)
    async with the_app.run_test(size=LARGE) as pilot:
        await _open(pilot)
        assert "Ollama" not in _names(the_app)
        answers(OLLAMA)
        await pilot.press("r")
        await _shown(pilot, "Ollama")
        answers()
        await pilot.press("r")
        assert await until(pilot, lambda: "Ollama" not in _names(the_app))


async def test_ac190_the_other_keys_leave_a_found_server_alone(
    answers: Callable[..., None],
) -> None:
    """P10: nothing of it is stored, so there is nothing to test or remove."""
    answers(OLLAMA)
    backend = Backend(by_command={**replies(), ("models", "test"): json.dumps({})})
    the_app = app(backend, chosen=ModelTuiSelection)
    async with the_app.run_test(size=LARGE) as pilot:
        await _open(pilot)
        await _shown(pilot, "Ollama")
        await pilot.press("t", "x", "ctrl+k")
        await settle(pilot, 8)
        assert type(the_app.screen).__name__ == "ProvidersScreen"
        done = [c for c in backend.calls if c[:1] == ("models",) and c[1] != "list"]
        assert done == []
