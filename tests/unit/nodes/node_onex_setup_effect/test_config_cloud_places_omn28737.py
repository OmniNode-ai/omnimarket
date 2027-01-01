# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""/config says for each provider whether it is here, in the cloud, or both (OMN-28737 AC1),
and offers a key that is only here for the cloud too.

Failure modes, listed before the code:

C1  a provider that is in both places, or only here, is not marked, or its cloud models lose
    their order
C2  a provider that only the cloud has is not shown, or is drawn as one of yours
C3  signed out, or without a cloud key, the page does not say what to do; with only own
    models it says anything, or a request leaves
C4  the list cannot be read and a provider is called "only on this computer"
C5  the server of 8 December makes the page fail, or no line says that models are missing
C6  `t` on a key that is only here and passes asks nothing; or it asks for a key that is in
    the cloud already, that failed its test, or that got its answer
C7  the page waits for a slow cloud before it shows
C8  the read of the list breaks and closes the page
C9  after a yes the page still says "only on this computer"
C10 `t`, then a yes: Esc says "stopped." while the key goes out all the same, the page still
    offers Esc, or nothing says how the save ended
C11 `t`, before the yes: Esc no longer stops the test or the reading, or the question comes, or
    the key goes, after it
C12 the question is asked again because the account's key changed meanwhile: Esc cannot stop
    the reading before it, although nothing is on its way
C13 after a "Not now" the Details promise a question that does not come, or do not say how the
    key can still go; or they promise one that the cloud makes impossible
C14 a command in the Details goes to another environment than the one in use
"""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr
from textual.coordinate import Coordinate
from textual.pilot import Pilot
from textual.widgets import DataTable, Static

from omnimarket.models.cloud_provider_sync.model_cloud_key_offer import (
    ModelCloudProviderPlaces,
)
from omnimarket.models.cloud_provider_sync.model_cloud_provider_sync import (
    ModelCloudProvider,
    ModelCloudProviderListResult,
)
from omnimarket.nodes.node_cloud_provider_sync_effect.handlers.handler_cloud_provider_sync import (
    HandlerCloudProviderWords,
    cloud_container_here,
)
from omnimarket.nodes.node_onex_setup_effect import tui_providers
from omnimarket.nodes.node_onex_setup_effect.cli_tui import (
    ModelTuiSelection,
    OnexTui,
    ProvidersScreen,
)
from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_cloud_places import (
    HandlerSetupCloudPlaces,
)
from tests.unit.nodes.node_onex_setup_effect import dplus_support as sup
from tests.unit.nodes.node_onex_setup_effect.dplus_support import offline
from tests.unit.nodes.node_onex_setup_effect.test_key_in_cloud_too_omn27629 import (
    KEY,
    _asked,
    _done,
    _Gateway,
    _no_cloud_offer,
    _seen,
    _until,
    gateway,
)
from tests.unit.nodes.node_onex_setup_effect.test_tui_cloud_sign_in_omn27629 import (
    _cloud_key,
    _sign_in,
)

__all__ = ["_no_cloud_offer", "gateway", "offline"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]


#: Under a key that is only here; true before and after a "Not now".
OFFER = (
    "t tests this key, then asks if cloud tasks may use it too. After Not now it does not "
    "ask again; then run: onex --dev models cloud add openrouter"
)


def _in_cloud(provider: str, *models: str, old: bool = False) -> dict[str, Any]:
    row: dict[str, Any] = {
        "api_key_ref": f"ref-{provider}",
        "provider": provider,
        "created_at": "2026-12-01T00:00:00Z",
    }
    return row if old else {**row, "models": list(models), "version": 1}


def _ready(tmp_path: Path, gateway: _Gateway) -> None:
    _sign_in(tmp_path)
    _cloud_key(tmp_path, gateway.url)


async def _open(app: OnexTui, pilot: Pilot[int]) -> ProvidersScreen:
    await sup.start(pilot)
    await sup.command(pilot, "config")
    await _until(pilot, lambda: isinstance(app.screen, ProvidersScreen))
    page = app.screen
    assert isinstance(page, ProvidersScreen)
    return page


def _keys(page: ProvidersScreen) -> list[str]:
    return [str(key.value) for key in page.query_one("#providers", DataTable).rows]


async def _on(pilot: Pilot[int], page: ProvidersScreen, provider: str) -> str:
    """The Details of ``provider``, on one line."""
    await _until(pilot, lambda: provider in _keys(page))
    table = page.query_one("#providers", DataTable)
    table.move_cursor(row=_keys(page).index(provider))
    await _until(pilot, lambda: page.current() == provider)
    await sup.settle(pilot)
    return " ".join(str(page.query_one("#details", Static).render()).split())


def _status(page: ProvidersScreen, provider: str) -> str:
    table = page.query_one("#providers", DataTable)
    return str(table.get_cell_at(Coordinate(_keys(page).index(provider), 2)))


async def test_c1_c2_each_provider_says_where_it_is(
    gateway: _Gateway, tmp_path: Path
) -> None:
    _ready(tmp_path, gateway)
    gateway.rows = [
        _in_cloud("openrouter", "z/first", "a/second"),
        _in_cloud("anthropic", "claude-b"),
        _in_cloud("deepseek", "chat"),
    ]
    app = sup.app()
    async with app.run_test(size=(140, 40)) as pilot:
        page = await _open(app, pilot)
        await _until(pilot, lambda: "deepseek" in _keys(page))
        both = await _on(pilot, page, "openrouter")
        assert (
            "On this computer and in cloud dev [cloud models: z/first, a/second]."
            in both
        ), both
        assert "All of them: onex --dev models cloud" in both
        there = await _on(pilot, page, "deepseek")
        assert "Only in cloud dev [cloud models: chat]." in there, there
        assert "To use it on this computer too, add its key here." in there
        assert _status(page, "anthropic") == "Only in cloud dev"
        keys = _keys(page)
        assert keys.index("openrouter") < keys.index("_head") < keys.index("anthropic")
    assert gateway.bodies == []


async def test_c1_a_provider_that_is_only_here(
    gateway: _Gateway, tmp_path: Path
) -> None:
    _ready(tmp_path, gateway)
    app = sup.app()
    async with app.run_test(size=(140, 40)) as pilot:
        page = await _open(app, pilot)
        await _until(pilot, lambda: bool(page._cloud.places))
        said = await _on(pilot, page, "openrouter")
        assert "Only on this computer." in said, said
        assert OFFER in said, said


async def test_c13_without_the_accounts_name_no_question_is_promised(
    gateway: _Gateway, tmp_path: Path
) -> None:
    _ready(tmp_path, gateway)
    gateway.whoami_status = 404
    app = sup.app()
    async with app.run_test(size=(140, 40)) as pilot:
        page = await _open(app, pilot)
        await _until(pilot, lambda: bool(page._cloud.places))
        said = await _on(pilot, page, "openrouter")
        assert "Only on this computer." in said, said
        assert "asks if cloud tasks" not in said, said
        assert "models cloud add" not in said, said


@pytest.mark.parametrize(
    ("environment", "command"),
    [("prod", "onex models cloud"), ("staging", "onex --staging models cloud")],
)
def test_c14_the_details_name_commands_for_the_environment_in_use(
    environment: str, command: str
) -> None:
    listed = ModelCloudProviderListResult(
        environment=environment,
        team="a-team",
        providers=(
            ModelCloudProvider(provider="openrouter", here=True, in_cloud=False),
        ),
    )
    places = HandlerCloudProviderWords(cloud_container_here()).handle(listed)

    lines = HandlerSetupCloudPlaces().handle(places, "openrouter", hosted=True)

    assert lines[1].endswith(f"then run: {command} add openrouter"), lines
    assert lines[-1] == f"All of them: {command}"


@pytest.mark.parametrize(
    ("state", "said"),
    [
        ("signed_out", "You are not signed in to cloud dev. Run: onex --dev login"),
        ("no_cloud_key", "Cloud dev needs a cloud key. Run: onex --dev cloud login"),
        ("own_models_only", ""),
    ],
)
async def test_c3_without_a_cloud_one_line_says_what_to_do(
    state: str,
    said: str,
    gateway: _Gateway,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if state != "signed_out":
        _sign_in(tmp_path)
    if state == "own_models_only":
        _cloud_key(tmp_path, gateway.url)
        from omnimarket.handlers import model_scope_record

        monkeypatch.setattr(model_scope_record, "only_own_models", lambda: True)
        from omnimarket.nodes.node_cloud_provider_sync_effect.handlers import (
            handler_cloud_provider_sync,
        )

        monkeypatch.setattr(
            handler_cloud_provider_sync, "only_own_models", lambda: True
        )
    read: list[ModelCloudProviderPlaces] = []
    real = tui_providers.cloud_places_now

    def seen(here: tuple[str, ...]) -> ModelCloudProviderPlaces:
        read.append(real(here))
        return read[-1]

    monkeypatch.setattr(tui_providers, "cloud_places_now", seen)
    app = sup.app()
    async with app.run_test(size=(140, 40)) as pilot:
        page = await _open(app, pilot)
        await _until(pilot, lambda: bool(read))
        await sup.settle(pilot)
        details = await _on(pilot, page, "openrouter")
        assert "this computer." not in details.lower(), details
        if said:
            assert said in details, details
        else:
            assert "cloud" not in details.lower(), details
    assert gateway.bodies == []


async def test_c4_without_the_list_no_provider_is_only_here(
    gateway: _Gateway, tmp_path: Path
) -> None:
    _ready(tmp_path, gateway)
    gateway.list_status = 500
    app = sup.app()
    async with app.run_test(size=(140, 40)) as pilot:
        page = await _open(app, pilot)
        await _until(pilot, lambda: bool(page._cloud.note))
        said = await _on(pilot, page, "openrouter")
        assert "Cloud dev had a problem." in said, said
        assert "Only on this computer" not in said


async def test_c5_the_server_of_december(gateway: _Gateway, tmp_path: Path) -> None:
    _ready(tmp_path, gateway)
    gateway.rows = [_in_cloud("openrouter", old=True)]
    app = sup.app()
    async with app.run_test(size=(140, 40)) as pilot:
        page = await _open(app, pilot)
        await _until(pilot, lambda: bool(page._cloud.places))
        said = await _on(pilot, page, "openrouter")
        assert "On this computer and in cloud dev." in said, said
        assert "Cloud dev does not show models and their order yet." in said


@pytest.mark.parametrize("why", ["here_only", "in_cloud", "failed", "answered"])
async def test_c6_t_offers_a_key_that_is_only_here_once(
    why: str, gateway: _Gateway, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ready(tmp_path, gateway)
    if why == "in_cloud":
        gateway.rows = [_in_cloud("openrouter", "z/first")]
    saved = None if why == "failed" else (SecretStr(KEY), (sup.AION2,))
    looked: list[str] = []

    def saved_key(provider: str) -> Any:
        looked.append(provider)
        return saved

    monkeypatch.setattr(tui_providers, "saved_cloud_key", saved_key)
    tested = json.dumps(
        {"provider": "openrouter", "model": sup.AION2, "status": "passed"}
    )
    backend = sup.Backend(by_command={**sup.replies(), ("models", "test"): tested})
    app = sup.app(backend)

    def tests() -> int:
        return sum(call[:2] == ("models", "test") for call in backend.calls)

    async with app.run_test(size=(140, 40), notifications=True) as pilot:
        page = await _open(app, pilot)
        await _until(pilot, lambda: bool(page._cloud.places))
        await _on(pilot, page, "openrouter")
        if (
            why == "here_only"
        ):  # what the cloud lists from the first read after the save
            gateway.after_save = [_in_cloud("openrouter", sup.AION2)]
        page.query_one("#providers").focus()
        await pilot.press("t")
        if why == "here_only":
            await _until(pilot, lambda: _asked(app))
            await pilot.press("down", "enter")
            await _until(pilot, lambda: bool(gateway.bodies))
            await _done(app, pilot)
            assert "now works in the cloud too" in _seen(app)
            await _until(  # C9: without a refresh by hand
                pilot, lambda: any(row.in_cloud for row in page._cloud.places)
            )
        elif why == "answered":
            await _until(pilot, lambda: _asked(app))
            await pilot.press("escape")
            await _until(pilot, lambda: not _asked(app))
            await _done(app, pilot)
            said = await _on(pilot, page, "openrouter")
            assert OFFER in said, said  # C13
            await pilot.press("t")
            await _until(pilot, lambda: tests() == 2)
            await _done(app, pilot)
            assert not _asked(app)
        else:
            await _until(pilot, lambda: tests() == 1)
            await _done(app, pilot)
            assert not _asked(app)
    bodies = [(b["provider"], b["key_value"], b["models"]) for b in gateway.bodies]
    assert bodies == ([("openrouter", KEY, [sup.AION2])] if why == "here_only" else [])
    assert bool(looked) == (why != "in_cloud")


class _Held:
    """A place where the cloud, or the test of a key, waits until it is let go."""

    def __init__(self) -> None:
        self.reached = threading.Event()
        self._go = threading.Event()

    def wait(self) -> None:
        self.reached.set()
        self._go.wait(40)

    def let_go(self) -> None:
        self._go.set()


class _SlowTest(sup.Backend):
    """`onex models test` passes, once it is let go."""

    def __init__(self, held: _Held | None = None) -> None:
        tested = {"provider": "openrouter", "model": sup.AION2, "status": "passed"}
        super().__init__(
            by_command={**sup.replies(), ("models", "test"): json.dumps(tested)}
        )
        self.held = held

    async def capture(
        self, argv: tuple[str, ...], stdin: str | None = None
    ) -> tuple[int, str, str]:
        if self.held is not None and argv[:2] == ("models", "test"):
            await asyncio.to_thread(self.held.wait)
        return await super().capture(argv, stdin)


@pytest.fixture
def only_here(
    gateway: _Gateway, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> _Gateway:
    """OpenRouter's key is saved here and not in the cloud."""
    _ready(tmp_path, gateway)
    saved = (SecretStr(KEY), (sup.AION2,))
    monkeypatch.setattr(tui_providers, "saved_cloud_key", lambda _provider: saved)
    return gateway


async def _press_t(
    app: OnexTui, pilot: Pilot[int], then: Callable[[], object] = lambda: None
) -> ProvidersScreen:
    """``then`` happens before the key, when the page itself has read the cloud's list."""
    page = await _open(app, pilot)
    await _until(pilot, lambda: bool(page._cloud.places))
    await _on(pilot, page, "openrouter")
    then()
    page.query_one("#providers").focus()
    await pilot.press("t")
    return page


def _chip(page: ProvidersScreen) -> str:
    """What runs, at the right of the key line."""
    return " ".join(str(chip.render()) for chip in page.query("#job-chip"))


def _note(page: ProvidersScreen) -> str:
    return " ".join(str(page.query_one("#note", Static).render()).split())


@pytest.mark.parametrize(
    ("held_at", "status", "end"),
    [
        ("list", 201, "Your OpenRouter key now works in the cloud too."),
        ("save", 201, "Your OpenRouter key now works in the cloud too."),
        ("save", 422, "The cloud did not take your OpenRouter key: it had a problem."),
        ("save", 502, "it may or may not be saved there."),
    ],
    ids=["before_it_leaves", "saved", "refused", "lost"],
)
async def test_c10_after_the_yes_esc_does_not_stop_the_save_and_its_end_is_said(
    held_at: str, status: int, end: str, only_here: _Gateway
) -> None:
    if status != 201:
        only_here.status, only_here.answer = status, {}
    held = _Held()
    app = sup.app(_SlowTest())
    async with app.run_test(size=(140, 40), notifications=True) as pilot:
        try:
            page = await _press_t(app, pilot)
            await _until(pilot, lambda: _asked(app))
            if held_at == "list":  # read again right before the save
                only_here.on_list = held.wait
            else:
                only_here.on_save = held.wait
            await pilot.press("down", "enter")
            await _until(pilot, held.reached.is_set)
            await _until(pilot, lambda: "saving" in _chip(page))
            assert "esc" not in _chip(page), _chip(page)
            assert "Saving your OpenRouter key in the cloud" in _note(page)
            await pilot.press("escape")
            await _until(pilot, lambda: "still working" in _note(page))
            await pilot.press("escape")
            await sup.settle(pilot)
            assert app.screen is page
            assert "stopped." not in _note(page)
        finally:
            held.let_go()
        await _done(app, pilot)
        assert end in _note(page), _note(page)
    assert [body["key_value"] for body in only_here.bodies] == [KEY]


@pytest.mark.parametrize("held_at", ["test", "list"])
async def test_c11_before_the_yes_esc_stops_and_no_question_comes(
    held_at: str, only_here: _Gateway
) -> None:
    held = _Held()
    app = sup.app(_SlowTest(held if held_at == "test" else None))

    def hold() -> None:
        if held_at == "list":
            only_here.on_list = held.wait

    async with app.run_test(size=(140, 40), notifications=True) as pilot:
        try:
            page = await _press_t(app, pilot, hold)
            await _until(pilot, held.reached.is_set)
            await _until(pilot, lambda: "testing · esc cancel" in _chip(page))
            await pilot.press("escape")
            await _until(pilot, lambda: "stopped." in _note(page))
        finally:
            held.let_go()
        await _done(app, pilot)
        await pilot.pause(1)
        assert app.screen is page
        assert not _asked(app)
        assert "stopped." in _note(page)
    assert only_here.bodies == []


async def test_c12_before_the_second_question_esc_stops_again(
    only_here: _Gateway,
) -> None:
    """Someone in the account saves a key while the box is open, so the yes was for something
    else, and onex reads the list again."""
    held, reads = _Held(), []

    def read() -> None:
        reads.append(1)
        if len(reads) == 2:  # the first is the look right before the save
            held.wait()

    app = sup.app(_SlowTest())
    async with app.run_test(size=(140, 40), notifications=True) as pilot:
        try:
            page = await _press_t(app, pilot)
            await _until(pilot, lambda: _asked(app))
            only_here.rows = [_in_cloud("openrouter", "z/first")]
            only_here.on_list = read
            await pilot.press("down", "enter")
            await _until(pilot, held.reached.is_set)
            await _until(pilot, lambda: "testing · esc cancel" in _chip(page))
            await pilot.press("escape")
            await _until(pilot, lambda: "stopped." in _note(page))
        finally:
            held.let_go()
        await _done(app, pilot)
        await pilot.pause(1)
        assert not _asked(app)
        assert "stopped." in _note(page)
    assert only_here.bodies == []


@pytest.mark.parametrize("end", ["read", "esc", "broken"])
async def test_c15_t_before_the_clouds_list_is_read_still_asks(
    end: str, only_here: _Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The test of a key can end before the list has come. onex waits for the list then."""
    cloud = _Held()
    read = tui_providers.cloud_places_now

    def slow(here: tuple[str, ...]) -> ModelCloudProviderPlaces:
        cloud.wait()
        if end == "broken":
            raise RuntimeError("no list")
        return read(here)

    monkeypatch.setattr(tui_providers, "cloud_places_now", slow)
    backend = _SlowTest()
    app = sup.app(backend)

    def tested() -> bool:
        return any(call[:2] == ("models", "test") for call in backend.calls)

    async with app.run_test(size=(140, 40), notifications=True) as pilot:
        try:
            page = await _open(app, pilot)
            await _until(pilot, cloud.reached.is_set)
            await _on(pilot, page, "openrouter")
            page.query_one("#providers").focus()
            await pilot.press("t")
            await _until(pilot, tested)
            await pilot.pause(0.5)
            assert not page._cloud.places
            assert not _asked(app)
            if end == "esc":
                assert page._busy  # the page says that it still works
                await pilot.press("escape")
                await _until(pilot, lambda: not page._busy)
        finally:
            cloud.let_go()
        if end == "read":
            await _until(pilot, lambda: _asked(app))
            await pilot.press("escape")
            await _until(pilot, lambda: not _asked(app))
        await _done(app, pilot)
        await _until(pilot, lambda: bool(page._cloud.places))
        assert not _asked(app)
        if end != "esc":
            assert "Tested" in _note(page)
    assert only_here.bodies == []


async def test_c17_t_waits_for_the_read_that_took_the_place_of_the_first(
    only_here: _Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A second read starts while t waits. The end of the first says nothing about the list."""
    first, second = _Held(), _Held()
    holds = [first]
    read = tui_providers.cloud_places_now

    def slow(here: tuple[str, ...]) -> ModelCloudProviderPlaces:
        holds[-1].wait()
        return read(here)

    monkeypatch.setattr(tui_providers, "cloud_places_now", slow)
    backend = _SlowTest()
    app = sup.app(backend)
    async with app.run_test(size=(140, 40), notifications=True) as pilot:
        try:
            page = await _open(app, pilot)
            await _until(pilot, first.reached.is_set)
            await _on(pilot, page, "openrouter")
            page.query_one("#providers").focus()
            await pilot.press("t")
            await _until(
                pilot,
                lambda: any(c[:2] == ("models", "test") for c in backend.calls),
            )
            await pilot.pause(0.5)
            holds.append(second)
            page._read_again()
            await _until(pilot, second.reached.is_set)
            first.let_go()
            await pilot.pause(0.7)
            assert page._busy
            assert not _asked(app)
            second.let_go()
            await _until(pilot, lambda: _asked(app))
        finally:
            first.let_go()
            second.let_go()
        await pilot.press("escape")
        await _done(app, pilot)
    assert only_here.bodies == []


@pytest.mark.parametrize("refreshed", [False, True], ids=["alone", "with_a_refresh"])
async def test_c16_a_page_opened_before_the_models_are_read_knows_the_cloud(
    refreshed: bool, only_here: _Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    """/config opens at once. Until onex has read the models of this computer, the page
    knows no provider of it, so it asks again when they come."""
    asked: list[tuple[str, ...]] = []
    read = tui_providers.cloud_places_now

    def noted(here: tuple[str, ...]) -> ModelCloudProviderPlaces:
        places = read(here)
        asked.append(here)
        return places

    monkeypatch.setattr(tui_providers, "cloud_places_now", noted)
    app = sup.app(_SlowTest())
    load, models = app.load_selection, asyncio.Event()

    async def late() -> ModelTuiSelection:
        await models.wait()
        return await load()

    monkeypatch.setattr(app, "load_selection", late)
    async with app.run_test(size=(140, 40), notifications=True) as pilot:
        page = await _open(app, pilot)
        await _until(pilot, lambda: asked == [()])
        assert page.reading
        if refreshed:
            page.action_refresh()
        models.set()
        await _on(pilot, page, "openrouter")

        def details() -> str:
            return " ".join(str(page.query_one("#details", Static).render()).split())

        await _until(pilot, lambda: "Only on this computer." in details())
        page.query_one("#providers").focus()
        await pilot.press("t")
        await _until(pilot, lambda: _asked(app))
        await pilot.press("escape")
        await _done(app, pilot)
    assert only_here.bodies == []


async def test_c7_the_page_shows_while_the_cloud_is_slow(
    gateway: _Gateway, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ready(tmp_path, gateway)
    go = threading.Event()

    def slow(_here: tuple[str, ...]) -> ModelCloudProviderPlaces:
        go.wait(20)
        return ModelCloudProviderPlaces()

    monkeypatch.setattr(tui_providers, "cloud_places_now", slow)
    app = sup.app()
    async with app.run_test(size=(140, 40)) as pilot:
        page = await _open(app, pilot)
        try:
            said = await _on(pilot, page, "openrouter")
            assert "Last test" in said, said
            assert not go.is_set()
        finally:
            go.set()


async def test_c8_a_read_that_breaks_leaves_the_page_open(
    gateway: _Gateway, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ready(tmp_path, gateway)
    read: list[int] = []

    def broken(_here: tuple[str, ...]) -> ModelCloudProviderPlaces:
        read.append(1)
        raise OSError("no more files")

    monkeypatch.setattr(tui_providers, "cloud_places_now", broken)
    app = sup.app()
    async with app.run_test(size=(140, 40)) as pilot:
        page = await _open(app, pilot)
        await _until(pilot, lambda: bool(read))
        said = " ".join((await _on(pilot, page, "openrouter")).split())
        assert "Last test" in said, said
        assert "onex could not compare this list with your cloud." in said, said
        assert app.screen is page
