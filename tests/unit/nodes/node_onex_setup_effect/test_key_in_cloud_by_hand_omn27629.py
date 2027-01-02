# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27629 AC16: the offer to use a provider key in the cloud too, reached the way a
person reaches it. Every key here is pressed: /config, a provider, the key, Save.

The tests of test_key_in_cloud_too_omn27629.py start at the save itself, and so passed
while the add window saved a key without ever asking. Failure modes, written before the
repair:

  W1  one of the ways that save a provider key does not ask: adding a provider, changing
      a key on Providers, changing it in the models window
  W2  a way asks twice, or sends the key twice, or sends it before the yes
  W3  the key goes without the models it was saved with, or is seen on a command line or
      on the screen
  W4  the window asks although no key was typed: a further model for a saved key
  W5  the window asks for a key that failed its test, or for a server the person runs
  W6  the window closes and the Models page does not say how it ended: a refusal, a lost
      answer, or that nobody is signed in
  W7  a task that waits for its first model runs under the box, runs twice, never runs,
      or hides that nobody is signed in
  W8  the cloud step breaks, and the window says that the key was not saved
  W9  signed out while the box is open, a yes still sends the key
  W10 a page promises that a key goes only to its provider, although a yes sends it to
      the cloud too; or the promise for a server the person runs, which holds, is gone
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr
from textual.pilot import Pilot
from textual.widgets import DataTable

from omnimarket.nodes.node_cloud_provider_sync_effect.handlers.handler_cloud_provider_sync import (
    HandlerCloudKeyOffer,
)
from omnimarket.nodes.node_onex_setup_effect.cli_tui import (
    KeyScreen,
    ModelPickScreen,
    OnexTui,
    ProviderModelsScreen,
    ProvidersScreen,
)
from tests.unit.nodes.node_onex_setup_effect import dplus_support as sup
from tests.unit.nodes.node_onex_setup_effect.dplus_support import offline
from tests.unit.nodes.node_onex_setup_effect.test_key_in_cloud_too_omn27629 import (
    ASK,
    KEY,
    LOGIN,
    _asked,
    _Backend,
    _Gateway,
    _no_cloud_offer,
    _seen,
    _until,
    gateway,
)
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import _hosted_listing
from tests.unit.nodes.node_onex_setup_effect.test_tui_cloud_sign_in_omn27629 import (
    _cloud_key,
    _sign_in,
    _sign_out,
)

__all__ = ["_no_cloud_offer", "gateway", "offline"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

ADD, CHANGE, CHANGE_IN_MODELS = "add", "change", "change_in_models"
WAYS = (ADD, CHANGE, CHANGE_IN_MODELS)
TASK = "What does this file do?"
SERVER = "https://models.example.test/v1"
WIDE = (140, 40)


class _Commands(_Backend):
    """`onex models add` answers for the models it was given, as the real one does."""

    def __init__(self, status: str = "passed") -> None:
        found = json.dumps({"models": ["served/model"]})
        super().__init__(
            by_command={**sup.replies(), ("models", "discover"): found}, fail=()
        )
        self.status = status

    async def capture(
        self, argv: tuple[str, ...], stdin: str | None = None
    ) -> tuple[int, str, str]:
        if argv[:2] != ("models", "add"):
            return await super().capture(argv, stdin)
        self.calls.append(argv)
        self.stdins.append(stdin)
        rest = {"provider": argv[2], "status": self.status}
        rows = [json.dumps({"model": m, **rest}) for m in _models(argv)]
        return int(self.status != "passed"), "\n".join(rows), ""


def _models(argv: tuple[str, ...]) -> list[str]:
    return [argv[at + 1] for at, part in enumerate(argv) if part == "--model"]


def _adds(backend: _Commands) -> list[tuple[str, ...]]:
    return [c for c in backend.calls if c[:2] == ("models", "add")]


def _app(backend: _Commands) -> OnexTui:
    app = sup.app(backend)
    app._list_models, _ = _hosted_listing()
    return app


async def _go_to(app: OnexTui, pilot: Pilot[int], provider: str) -> None:
    """/config, and down to ``provider``."""
    await sup.start(pilot)
    await sup.command(pilot, "config")
    await _until(pilot, lambda: isinstance(app.screen, ProvidersScreen))
    page: Any = app.screen
    for _ in range(30):
        if page.current() == provider:
            return
        await pilot.press("down")
    raise AssertionError(f"{provider} is not on the page")


async def _type(app: OnexTui, pilot: Pilot[int], *parts: str) -> None:
    await _until(pilot, lambda: isinstance(app.screen, KeyScreen))
    await pilot.press(*(key for part in parts for key in _keys(part)), "enter")


def _keys(part: str) -> tuple[str, ...]:
    return (part,) if part == "tab" else tuple(part)


async def _models_listed(app: OnexTui, pilot: Pilot[int]) -> None:
    await _until(
        pilot,
        lambda: (
            isinstance(app.screen, ProviderModelsScreen)
            and app.screen._accepted
            and bool(sup.one(app, "#found").entries)
        ),
    )


async def _save_a_key(app: OnexTui, pilot: Pilot[int], way: str) -> None:
    """Everything a person presses until the key is on its way to `onex models add`."""
    await _go_to(app, pilot, "anthropic" if way == ADD else "openrouter")
    if way == CHANGE:
        await pilot.press("ctrl+k")
        await _type(app, pilot, KEY)
        return
    await pilot.press("enter")
    if way == CHANGE_IN_MODELS:
        await _until(pilot, lambda: isinstance(app.screen, ProviderModelsScreen))
        await sup.settle(pilot)
        await pilot.press("ctrl+k")
    await _type(app, pilot, KEY)
    await _models_listed(app, pilot)
    if way == ADD:
        await pilot.press("space")
    await pilot.press("ctrl+s")


async def _over(app: OnexTui, pilot: Pilot[int]) -> None:
    """The save has ended, and with it the window."""
    await _until(
        pilot,
        lambda: (
            not any(isinstance(s, ProviderModelsScreen) for s in app.screen_stack)
            and not _asked(app)
            and not getattr(app.screen, "_busy", False)
        ),
    )
    await sup.settle(pilot)


async def _page_alone(app: OnexTui, pilot: Pilot[int]) -> str:
    """What stays to be read once the toasts are gone."""
    app.clear_notifications()
    await _until(pilot, lambda: not sup.toasts(app))
    return _seen(app)


@pytest.fixture
def signed_in(tmp_path: Path, gateway: _Gateway) -> _Gateway:
    _sign_in(tmp_path)
    _cloud_key(tmp_path, gateway.url)
    return gateway


@pytest.mark.parametrize("size", [(80, 24), WIDE], ids=["80x24", "140x40"])
@pytest.mark.parametrize("way", WAYS)
async def test_w1_w2_w3_every_way_asks_once_and_a_yes_sends_the_key_once(
    way: str,
    size: tuple[int, int],
    signed_in: _Gateway,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    backend = _Commands()
    app = _app(backend)
    async with app.run_test(size=size, notifications=True) as pilot:
        await _save_a_key(app, pilot, way)
        await _until(pilot, lambda: _asked(app))
        await sup.settle(pilot)
        asked = _seen(app)
        assert asked.count(ASK) == 1
        assert signed_in.bodies == []
        await pilot.press("down", "enter")
        await _until(pilot, lambda: bool(signed_in.bodies))
        await _over(app, pilot)
        page = await _page_alone(app, pilot)
        assert "now works in the cloud too" in page, page
        if way != CHANGE:
            assert isinstance(app.screen, ModelPickScreen)
    (body,) = signed_in.bodies
    (added,) = _adds(backend)
    assert body["key_value"] == KEY
    assert body["provider"] == added[2]
    assert body["models"] == _models(added)
    assert body["models"]
    assert KEY not in " ".join(part for call in backend.calls for part in call)
    assert KEY not in asked + page + caplog.text


@pytest.mark.parametrize("key", ["enter", "escape"])
@pytest.mark.parametrize("way", WAYS)
async def test_w2_a_no_sends_nothing_and_the_key_stays_saved(
    way: str, key: str, signed_in: _Gateway
) -> None:
    backend = _Commands()
    app = _app(backend)
    async with app.run_test(size=WIDE, notifications=True) as pilot:
        await _save_a_key(app, pilot, way)
        await _until(pilot, lambda: _asked(app))
        await pilot.press(key)
        await _over(app, pilot)
        assert "in the cloud too" not in _seen(app)
        if way != CHANGE:
            assert isinstance(app.screen, ModelPickScreen)
    assert len(_adds(backend)) == 1
    assert signed_in.bodies == []


async def test_w4_a_further_model_for_a_saved_key_asks_nothing(
    signed_in: _Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = _Commands()
    app = _app(backend)
    monkeypatch.setattr(app, "_stored_key", lambda _provider: SecretStr(KEY))
    async with app.run_test(size=WIDE, notifications=True) as pilot:
        await _go_to(app, pilot, "openrouter")
        await pilot.press("enter")
        await _models_listed(app, pilot)
        table = sup.one(app, "#found")
        new = "openrouter/free"
        await _until(pilot, lambda: new in {e.model_id for e in table.entries})
        rows = app.screen.query_one("#mt-rows", DataTable)
        rows.move_cursor(row=rows.get_row_index(f"openrouter\t{new}"))
        await pilot.press("space")
        assert new in {e.model_id for e in table.ticked}
        await pilot.press("ctrl+s")
        await _over(app, pilot)
        # /config itself says where each provider is; the question and its answers are not there.
        seen = _seen(app)
        assert not [
            w for w in (ASK, LOGIN, "works in the cloud", "was not sent") if w in seen
        ]
    assert [c for c in backend.calls if c[:2] == ("models", "add-model")]
    assert signed_in.bodies == []


@pytest.mark.parametrize("status", ["failed", "throttled"])
async def test_w5_a_key_that_failed_its_test_is_not_offered(
    status: str, signed_in: _Gateway
) -> None:
    backend = _Commands(status)
    app = _app(backend)
    async with app.run_test(size=WIDE, notifications=True) as pilot:
        await _save_a_key(app, pilot, ADD)
        await _until(pilot, lambda: bool(_adds(backend)))
        await _until(pilot, lambda: not getattr(app.screen, "_busy", False))
        await sup.settle(pilot, 12)  # a failed test may leave the window open
        assert ASK not in _seen(app)
    assert len(_adds(backend)) == 1
    assert signed_in.bodies == []


async def test_w5_a_server_the_person_runs_is_not_offered(signed_in: _Gateway) -> None:
    backend = _Commands()
    app = _app(backend)
    async with app.run_test(size=WIDE, notifications=True) as pilot:
        await _go_to(app, pilot, "openai_compatible")
        await pilot.press("enter")
        await _until(pilot, lambda: isinstance(app.screen, KeyScreen))
        assert "Your key is sent only to this address." in _seen(app)  # W10: kept
        await _type(app, pilot, SERVER, "tab", KEY)
        await _models_listed(app, pilot)
        if not sup.one(app, "#found").ticked:
            await pilot.press("space")
        await pilot.press("ctrl+s")
        await _over(app, pilot)
        assert ASK not in _seen(app)
    (added,) = _adds(backend)
    assert SERVER in added
    assert backend.stdins[backend.calls.index(added)] == f"{KEY}\n"
    assert signed_in.bodies == []


@pytest.mark.parametrize(
    ("status", "said"),
    [
        (
            422,
            "The cloud did not take your Anthropic key: no such plan. It still works on "
            "this computer.",
        ),
        (
            502,
            "The cloud could not finish saving your Anthropic key, so it may or may "
            "not be saved there. Look at Provider API Keys on the web. The key works on this "
            "computer.",
        ),
    ],
    ids=["refused", "lost"],
)
async def test_w6_the_models_page_says_how_it_ended(
    status: int, said: str, signed_in: _Gateway
) -> None:
    signed_in.status = status
    signed_in.answer = {"detail": "no such plan"} if status == 422 else {}
    app = _app(_Commands())
    async with app.run_test(size=(80, 24), notifications=True) as pilot:
        await _save_a_key(app, pilot, ADD)
        await _until(pilot, lambda: _asked(app))
        await pilot.press("down", "enter")
        await _over(app, pilot)
        page = await _page_alone(app, pilot)
        assert isinstance(app.screen, ModelPickScreen)
        assert said in page, page


async def test_w6_signed_out_the_models_page_says_how_to_use_it_in_the_cloud(
    gateway: _Gateway,
) -> None:
    backend = _Commands()
    app = _app(backend)
    async with app.run_test(size=(80, 24), notifications=True) as pilot:
        await _save_a_key(app, pilot, ADD)
        await _over(app, pilot)
        page = await _page_alone(app, pilot)
        assert isinstance(app.screen, ModelPickScreen)
        assert LOGIN in page, page
    assert gateway.bodies == []


@pytest.mark.parametrize("state", ["yes", "no", "signed_out"])
async def test_w7_a_task_that_waits_runs_once_after_the_answer(
    state: str, gateway: _Gateway, tmp_path: Path
) -> None:
    if state != "signed_out":
        _sign_in(tmp_path)
        _cloud_key(tmp_path, gateway.url)
    backend = _Commands()
    app = _app(backend)

    def tasks() -> list[str]:
        return [call[1] for call in backend.calls if call[:1] == ("delegate",)]

    async with app.run_test(size=WIDE, notifications=True) as pilot:
        await _go_to(app, pilot, "anthropic")
        await pilot.press("enter")
        await _type(app, pilot, KEY)
        await _models_listed(app, pilot)
        app.kept_task = TASK
        await pilot.press("space", "ctrl+s")
        if state == "signed_out":
            await _until(pilot, lambda: LOGIN in _seen(app))
        else:
            await _until(pilot, lambda: _asked(app))
            await sup.settle(pilot, 12)
            assert tasks() == []
            await pilot.press(*(("down", "enter") if state == "yes" else ("enter",)))
        await _until(pilot, lambda: bool(tasks()))
        await sup.settle(pilot, 12)
    assert tasks() == [TASK]
    assert len(gateway.bodies) == (state == "yes")


async def test_w8_a_broken_cloud_step_leaves_the_saved_key_as_it_is(
    signed_in: _Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = _Commands()

    def broken(*_: object) -> None:
        raise OSError("no more files")

    monkeypatch.setattr(HandlerCloudKeyOffer, "accept", broken)
    app = _app(backend)
    async with app.run_test(size=WIDE, notifications=True) as pilot:
        await _save_a_key(app, pilot, ADD)
        await _until(pilot, lambda: _asked(app))
        await pilot.press("down", "enter")
        await _over(app, pilot)
        page = await _page_alone(app, pilot)
        assert isinstance(app.screen, ModelPickScreen)
        assert "The cloud could not finish saving your" in page, page
        assert "may or may not be saved there" in page, page


async def test_w9_a_sign_out_while_the_box_is_open_sends_nothing(
    signed_in: _Gateway, tmp_path: Path
) -> None:
    backend = _Commands()
    app = _app(backend)
    async with app.run_test(size=WIDE, notifications=True) as pilot:
        await _save_a_key(app, pilot, ADD)
        await _until(pilot, lambda: _asked(app))
        _sign_out(tmp_path)
        await pilot.press("down", "enter")
        await _over(app, pilot)
        assert LOGIN in await _page_alone(app, pilot)
    assert signed_in.bodies == []


@pytest.mark.parametrize("way", [ADD, CHANGE])
async def test_w10_the_key_window_says_that_a_yes_sends_the_key_to_the_cloud(
    way: str,
) -> None:
    provider, host = (
        ("anthropic", "api.anthropic.com")
        if way == ADD
        else ("openrouter", "openrouter.ai")
    )
    promise = f"Your key is sent to {host}, and to the cloud only if you say yes."
    app = _app(_Commands())
    async with app.run_test(size=(80, 24), notifications=True) as pilot:
        await _go_to(app, pilot, provider)
        if way == ADD:  # its Details say it before the window opens
            details = str(sup.one(app, "#details").render())
            assert promise in " ".join(details.split()), details
        await pilot.press("enter" if way == ADD else "ctrl+k")
        await _until(pilot, lambda: isinstance(app.screen, KeyScreen))
        await sup.settle(pilot)
        assert promise in _seen(app), _seen(app)


async def test_w10_privacy_says_that_a_yes_sends_a_key_to_the_cloud() -> None:
    app = _app(_Commands())
    async with app.run_test(size=(80, 24), notifications=True) as pilot:
        await sup.start(pilot)
        await sup.command(pilot, "privacy")
        await _until(pilot, lambda: "Keys Stay here" in _seen(app))
        assert (
            "Each goes only to its own provider, and to the cloud if you say yes"
        ) in _seen(app), _seen(app)
