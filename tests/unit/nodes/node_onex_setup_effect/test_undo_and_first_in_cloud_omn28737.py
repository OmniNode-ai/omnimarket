# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every change of the models in the window, and ``u`` after a removal, with a stand-in
cloud (OMN-28737 AC6).

The changes are the real ``onex models`` commands on a real store in a temporary home. Only the
test of a key and the provider's list of models are stand-ins.

Failure modes, listed before the code:

U1  a removed model comes back only here: the account keeps the shorter list, or gets the list
    without the version it was read at
U2  a list that somebody else changed after the removal is overwritten, or nobody is told
U3  the line of the undo does not say how the cloud part ended, or says more than is known
U4  the undo of a removed provider sends something, or speaks of the cloud, which kept the key
U5  an undo that did not happen, because the setup changed since, sends something
U6  the cloud part breaks and the window says that the removal was not undone
U7  the removal reached the cloud, or may have, and the undo sends nothing, as the person signed
    out, went to another environment or the cloud still shows the list of before: nobody says
    that the cloud may have the shorter list
U8  the same is said when the cloud surely has not the shorter list
F1  a model tried first: the page hides how the cloud part ended, or says more than is known
D1  a removed model leaves the cloud's list too, or may have, and the page does not say so
D2  a removed provider's key stays in the cloud, and the page does not say so or where to take it
    out; or it says so when onex does not know it
D3  a removal says something about a cloud that is not used or has no such provider
W1  the models window adds, removes or does both, and nothing says how the cloud part ended; or
    the first of two ends is told as the last
W3  the removal after an added model says nothing about the cloud, and the page still says that
    both have the same
W2  the window could not finish, and hides what had gone to the cloud already
S1  more models for a saved key, or the same key again, saved from a page: the cloud line is lost
S2  the command's own words, such as "Checking that ...", are shown as if they came from the cloud
S3  a log line, a library's warning or a traceback on stderr is shown as if it came from the cloud
S5  the reason of a command that failed is lost with what is not the cloud's
S4  a person who types the command in a terminal gets what is meant for the window
B1  an error that nobody expected in the cloud part, such as a missing package for a proxy, ends a
    change that worked with an error: the window says "was not removed" and offers no undo
B2  the same when the state before the change cannot be read
B3  the same for the question after ``models add``
B4  ``models list`` shows no list then
B5  an error of the change itself, or Ctrl-C, is hidden with it
E1  a command that onex names has a flag that onex does not take, as for an environment of the
    person's own
T1  a key that is kept after a throttled test leaves its models only here, and nobody says so
T2  another key, about which nobody was asked, changes the cloud's models then
"""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import pytest
from omnibase_infra.gateway.client.store_gateway_credential import (
    StoreGatewayCredential,
)
from pydantic import SecretStr
from textual.pilot import Pilot
from textual.widgets import Button, DataTable, Static

from omnimarket.handlers import model_key_add
from omnimarket.handlers.handler_model_keys import fold_credential_events
from omnimarket.handlers.onex_launcher import onex_argv
from omnimarket.handlers.routing.byok_model_listing import (
    ModelByokListedModel,
    ModelByokModelListing,
)
from omnimarket.inference.local_byok_credential_adapter import (
    LocalByokCredentialStore,
    resolve_local_byok_credential_models,
)
from omnimarket.models.cloud_provider_sync.enum_cloud_sync import EnumCloudSyncWhy
from omnimarket.models.cloud_provider_sync.model_cloud_part import AS_DATA_FOR
from omnimarket.nodes.node_cloud_provider_sync_effect.handlers import (
    handler_cloud_provider_sync,
)
from omnimarket.nodes.node_local_secret_store_effect.handlers.handler_local_secret_store import (
    HandlerLocalSecretStore,
)
from omnimarket.nodes.node_local_secret_store_effect.models.model_local_secret_request import (
    ModelLocalSecretRequest,
)
from omnimarket.nodes.node_onex_setup_effect import tui_app
from omnimarket.nodes.node_onex_setup_effect.cli_feedback import RemovalUndo
from omnimarket.nodes.node_onex_setup_effect.cli_model_table import ModelTable
from omnimarket.nodes.node_onex_setup_effect.cli_tui import (
    OnexTui,
    ProviderModelsScreen,
    ProvidersScreen,
)
from omnimarket.nodes.node_onex_setup_effect.handlers.handler_onex_command import (
    HandlerOnexCommand,
)
from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_cloud_end import (
    HandlerSetupCloudEnd,
)
from omnimarket.nodes.node_onex_setup_effect.tui_base import (
    ModelTuiSelection,
    ModelTuiSetupChoice,
)
from tests.nodes.node_cloud_provider_sync_effect.computer import (
    PLANTED,
    Computer,
    computer,
    onex,
)
from tests.nodes.node_cloud_provider_sync_effect.test_models_add_in_cloud import tested
from tests.nodes.node_cloud_provider_sync_effect.test_models_cloud_order import lists
from tests.unit.nodes.node_onex_setup_effect import dplus_support as sup
from tests.unit.nodes.node_onex_setup_effect.dplus_support import offline
from tests.unit.nodes.node_onex_setup_effect.test_key_in_cloud_too_omn27629 import (
    _done,
    _until,
)

__all__ = ["computer", "lists", "offline", "onex", "tested"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

PROBLEM = "Cloud dev had a problem. It may or may not use the new order."
SAME = "Cloud dev now uses the same models and order."
ASKS = "Nothing was sent. Run: onex --dev models cloud order openai"
STAYS = (
    "Your OpenAI key is still in cloud dev, and cloud tasks can use it. To take it out there, "
    "disconnect it on the Provider API Keys page of the web app."
)
NOT_COMPARED = "Your change is saved here. onex could not compare it with your cloud."
SHORTER = (
    "Cloud dev may still have the shorter list of your OpenAI models. "
    "Run: onex --dev models cloud order openai"
)
#: What else a real command can write on stderr.
NOISE = (
    "models not compared: FileNotFoundError",
    "/srv/app/lib.py:7: UserWarning: this library is old",
    "Traceback (most recent call last):",
)


@pytest.fixture(autouse=True)
def both(computer: Computer, monkeypatch: pytest.MonkeyPatch) -> None:
    """OpenAI is here, stored as ``onex models add`` stores it, and in cloud dev with the
    same models. Gemini is here too, so that OpenAI is not the last provider."""
    computer.keep_key("gemini", "g")
    stored = HandlerLocalSecretStore().handle(
        ModelLocalSecretRequest(
            operation="set",
            secret_ref="llm.openai.api_key",
            value=SecretStr(PLANTED),
            force=True,
            models=("a", "b"),
        )
    )
    fold_credential_events(stored, LocalByokCredentialStore().db_path)
    computer.record_test("openai", "passed")
    computer.dev.add("openai", ["a", "b"])
    # A write without a clear answer is looked up in the list, with waits between the looks.
    monkeypatch.setattr(
        handler_cloud_provider_sync, "time", SimpleNamespace(sleep=lambda _s: None)
    )


def _here() -> list[str]:
    return list(resolve_local_byok_credential_models("openai"))


def _cloud(computer: Computer) -> list[str]:
    models: list[str] = computer.dev.active("openai")[0]["models"]
    return models


def _changed_there(computer: Computer, *models: str) -> None:
    """Someone in the account changes the models on the web page."""
    row = computer.dev.active("openai")[0]
    row["models"], row["version"] = list(models), row["version"] + 1


def _selection() -> ModelTuiSelection:
    entries = tuple(
        sup.model_entry(model, provider="openai").model_copy(
            update={"provider_label": "OpenAI"}
        )
        for model in _here()
    )
    first = ("openai", entries[0].model_id) if entries else None
    return ModelTuiSelection(entries=entries, first=first)


class _Commands(sup.Backend):
    """Runs the ``onex models`` commands that change something; the rest is canned."""

    def __init__(self, computer: Computer) -> None:
        super().__init__()
        self.computer = computer
        #: How the test of an added model ends.
        self.tests = "passed"

    async def capture(
        self, argv: tuple[str, ...], stdin: str | None = None
    ) -> tuple[int, str, str]:
        if argv[:2] == ("models", "test"):
            model = argv[argv.index("--model") + 1]
            return 0, json.dumps({"model": model, "status": self.tests}), ""
        if argv[0] != "models" or argv[1] not in (
            "add",
            "add-model",
            "first",
            "remove",
        ):
            return await super().capture(argv, stdin)
        self.calls.append(argv)
        run = (*argv[1:], *AS_DATA_FOR.get(argv[:2], ()))  # as the runner starts it
        ran = await asyncio.to_thread(self.computer.models, *run)
        after = () if ran.exit_code else NOISE  # an error is what a command says last
        said = (*NOISE, *ran.stderr.splitlines(), *after)
        return ran.exit_code, ran.stdout, "\n".join(said)

    async def stream(
        self,
        argv: tuple[str, ...],
        emit: Callable[[str], None],
        stdin: str | None = None,
    ) -> int:
        code, out, err = await self.capture(argv, stdin)
        for line in (*out.splitlines(), *err.splitlines()):
            emit(line)
        return code


@asynccontextmanager
async def _page(
    computer: Computer, page: str, commands: _Commands | None = None
) -> AsyncIterator[tuple[OnexTui, Pilot[int]]]:
    app = sup.app(commands or _Commands(computer), chosen=_selection)
    app.removal_undo = RemovalUndo()
    with pytest.MonkeyPatch.context() as clock:
        # The offer of the undo ends after 8 s, and on a busy computer the test presses
        # u later than that. Here it does not end; that it ends is tested elsewhere.
        clock.setattr(tui_app, "_now", lambda: 0.0)
        async with app.run_test(size=(140, 40), notifications=True) as pilot:
            await sup.start(pilot)
            await sup.command(pilot, page)
            await sup.settle(pilot)
            yield app, pilot


async def _remove(app: OnexTui, pilot: Pilot[int], left: list[str]) -> None:
    """x on the first row, then yes."""
    await pilot.press("x")
    await _until(pilot, lambda: bool(app.screen.query("#rm-yes")))
    app.screen.query_one("#rm-yes", Button).press()
    await _until(pilot, app.can_undo)
    await _done(app, pilot)
    assert _here() == left


def _pop_ups(app: OnexTui) -> list[str]:
    """The words of every pop-up from now on. One is gone after 3 s, and on a busy
    computer the test looks later than that."""
    said: list[str] = []
    shown = app.notify

    def notify(message: str, **how: Any) -> None:
        said.append(message)
        shown(message, **how)

    pytest.MonkeyPatch().setattr(app, "notify", notify)  # the app ends with its test
    return said


async def _pop_ups_of_removal(
    app: OnexTui, pilot: Pilot[int], left: list[str]
) -> list[str]:
    said = _pop_ups(app)
    await _remove(app, pilot, left)
    return said


async def _undone(app: OnexTui, pilot: Pilot[int], note: str = "#pnote") -> str:
    """What the page says after u."""
    await pilot.press("u")
    await _until(pilot, lambda: not app.can_undo())
    await _done(app, pilot)
    return _line(app, note)


def _line(app: OnexTui, note: str = "#pnote") -> str:
    said = " ".join(str(app.screen.query_one(note, Static).render()).split())
    assert not [line for line in NOISE if line in said], said  # S3, for every way here
    return said


async def test_u1_a_removed_model_comes_back_in_the_cloud_too(
    computer: Computer,
) -> None:
    async with _page(computer, "model") as (app, pilot):
        await _remove(app, pilot, ["b"])
        assert _cloud(computer) == ["b"]

        said = await _undone(app, pilot)

    assert _here() == _cloud(computer) == ["a", "b"]
    assert "a put back" in said, said
    assert SAME in said, said
    taken, back = (json.loads(one.body) for one in computer.dev.heard_of("PATCH"))
    assert taken == {"models": ["b"], "expected_version": 1}
    assert back == {"models": ["a", "b"], "expected_version": 2}
    assert computer.sent() == {"dev": 2, "staging": 0, "prod": 0}


async def test_u2_a_list_changed_there_meanwhile_is_not_overwritten(
    computer: Computer,
) -> None:
    async with _page(computer, "model") as (app, pilot):
        await _remove(app, pilot, ["b"])
        _changed_there(computer, "b", "c")

        said = await _undone(app, pilot)

    assert (_here(), _cloud(computer)) == (["a", "b"], ["b", "c"])
    assert "a put back" in said, said
    assert "in cloud dev: b, c" in said, said
    assert ASKS in said, said
    assert computer.sent()["dev"] == 1


@pytest.mark.parametrize("answer", ["problem", "stale"])
async def test_u3_the_undo_says_how_the_cloud_part_ended(
    computer: Computer, answer: str
) -> None:
    async with _page(computer, "model") as (app, pilot):
        await _remove(app, pilot, ["b"])
        if answer == "problem":
            computer.dev.refuse_write = (503, {})
        else:  # somebody changes them between the comparison and the write
            computer.dev.refuse_write = (409, {"detail": "stale"})

        said = await _undone(app, pilot)

    assert _here() == ["a", "b"]
    assert "a put back" in said, said
    ended = (
        PROBLEM
        if answer == "problem"
        else "The models changed somewhere else at the same time."
    )
    assert ended in said, said
    assert "now uses" not in said, said


async def test_u4_the_undo_of_a_provider_leaves_the_cloud_alone(
    computer: Computer,
) -> None:
    async with _page(computer, "config") as (app, pilot):
        await _remove(app, pilot, [])
        assert _cloud(computer) == ["a", "b"]  # the key stays there

        said = await _undone(app, pilot, "#note")

    assert _here() == _cloud(computer) == ["a", "b"]
    assert "OpenAI put back" in said, said
    assert "cloud" not in said.lower(), said
    assert computer.sent() == {"dev": 0, "staging": 0, "prod": 0}


async def test_u5_an_undo_that_did_not_happen_sends_nothing(
    computer: Computer,
) -> None:
    async with _page(computer, "model") as (app, pilot):
        await _remove(app, pilot, ["b"])
        computer.record_test("openai", "failed")  # another onex changed the setup

        said = await _undone(app, pilot)

    assert "Not undone: the setup changed since." in said, said
    assert _here() == _cloud(computer) == ["b"]
    assert computer.sent()["dev"] == 1


@pytest.mark.parametrize("step", ["stored_key", "cloud_model_orders"])
async def test_u6_a_cloud_part_that_breaks_does_not_deny_the_undo(
    computer: Computer, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    """Before the undo, and after it."""

    def broken(*_: object) -> None:
        raise RuntimeError("no such service")

    async with _page(computer, "model") as (app, pilot):
        await _remove(app, pilot, ["b"])
        monkeypatch.setattr(handler_cloud_provider_sync, step, broken)

        said = await _undone(app, pilot)

    assert _here() == ["a", "b"]
    assert "a put back" in said, said
    assert "Not undone" not in said, said
    assert "onex could not compare it with your cloud." in said, said


async def test_u7_an_undo_that_sends_nothing_after_an_unclear_removal_says_so(
    computer: Computer,
) -> None:
    """The removal can still arrive: the cloud's list only does not show it yet."""
    async with _page(computer, "model") as (app, pilot):
        computer.dev.refuse_write = (503, {})
        await _remove(app, pilot, ["b"])
        assert _cloud(computer) == ["a", "b"]
        computer.dev.refuse_write = None

        said = await _undone(app, pilot)

    assert _here() == _cloud(computer) == ["a", "b"]
    assert "a put back" in said, said
    assert SHORTER in said, said
    assert computer.sent()["dev"] == 1


@pytest.mark.parametrize("since", ["signed_out", "other_environment"])
@pytest.mark.parametrize("removal", ["sent", "unclear"])
async def test_u7_an_undo_without_that_cloud_says_what_it_may_still_have(
    computer: Computer, removal: str, since: str
) -> None:
    async with _page(computer, "model") as (app, pilot):
        if removal == "unclear":
            computer.dev.refuse_write = (503, {})
        await _remove(app, pilot, ["b"])
        if since == "signed_out":
            computer.sign_out()
        else:
            computer.use("staging")

        said = await _undone(app, pilot)

    assert _here() == ["a", "b"]
    assert "a put back" in said, said
    assert SHORTER in said, said
    assert computer.sent() == {"dev": 1, "staging": 0, "prod": 0}


async def test_u9_an_error_after_the_removal_was_sent_is_not_forgotten(
    computer: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The cloud has the shorter list, and the removal could not say so."""

    def no_words(_ended: object) -> str:
        raise RuntimeError("no words for this end")

    async with _page(computer, "model") as (app, pilot):
        with monkeypatch.context() as broken:
            broken.setattr(handler_cloud_provider_sync, "_order_words", no_words)
            await _remove(app, pilot, ["b"])
        assert _cloud(computer) == ["b"]
        assert NOT_COMPARED in _line(app)
        computer.sign_out()

        said = await _undone(app, pilot)

    assert _here() == ["a", "b"]
    assert "a put back" in said, said
    assert SHORTER in said, said


@pytest.mark.parametrize("why", ["not_sent", "back_there_already"])
async def test_u8_an_undo_is_quiet_when_the_cloud_has_not_the_shorter_list(
    computer: Computer, why: str
) -> None:
    async with _page(computer, "model") as (app, pilot):
        if why == "not_sent":
            computer.dev.refuse_write = (409, {"detail": "stale"})
        await _remove(app, pilot, ["b"])
        if why == "not_sent":
            computer.sign_out()
        else:
            _changed_there(computer, "a", "b")

        said = await _undone(app, pilot)

    assert _here() == _cloud(computer) == ["a", "b"]
    assert "a put back" in said, said
    assert "cloud" not in said.lower(), said


def _nothing(_: Computer) -> None:
    return


def _no_service(computer: Computer) -> None:
    computer.dev.refuse_write = (503, {})


def _other_list(computer: Computer) -> None:
    _changed_there(computer, "a", "c")


@pytest.mark.parametrize(
    ("before", "ended", "there"),
    [
        (_nothing, SAME, ["b", "a"]),
        (_no_service, PROBLEM, ["a", "b"]),
        (_other_list, ASKS, ["a", "c"]),
    ],
    ids=["sent", "problem", "changed_there"],
)
async def test_f1_try_first_says_how_the_cloud_part_ended(
    computer: Computer,
    before: Callable[[Computer], None],
    ended: str,
    there: list[str],
) -> None:
    before(computer)
    async with _page(computer, "model") as (app, pilot):
        await pilot.press("down", "enter")
        await _until(pilot, lambda: "now tried first" in _line(app))
        await _done(app, pilot)
        said = _line(app)

    assert "b is now tried first" in said, said
    assert ended in said, said
    assert (SAME in said) == (ended == SAME), said
    assert (_here(), _cloud(computer)) == (["b", "a"], there)


@pytest.mark.parametrize(
    ("before", "ended", "there"),
    [
        (_nothing, SAME, ["b"]),
        (_no_service, PROBLEM, ["a", "b"]),
        (_other_list, ASKS, ["a", "c"]),
    ],
    ids=["sent", "problem", "changed_there"],
)
async def test_d1_a_removed_model_says_how_the_cloud_part_ended(
    computer: Computer,
    before: Callable[[Computer], None],
    ended: str,
    there: list[str],
) -> None:
    before(computer)
    async with _page(computer, "model") as (app, pilot):
        shown = " ".join(await _pop_ups_of_removal(app, pilot, ["b"]))
        said = _line(app)

    assert "a removed (OpenAI)" in said, said
    assert ended in said, said
    assert (SAME in said) == (ended == SAME), said
    assert "Press u within 8 s to undo." in shown, shown
    assert _cloud(computer) == there


@pytest.mark.parametrize("known", [True, False], ids=["known", "not_known"])
async def test_d2_a_removed_provider_says_that_its_key_stays_in_the_cloud(
    computer: Computer, known: bool
) -> None:
    async with _page(computer, "config") as (app, pilot):
        if not known:
            computer.dev.list_answer = (500, "{}")
        await _remove(app, pilot, [])
        said = _line(app, "#note")

    assert "OpenAI removed" in said, said
    if known:
        assert STAYS in said, said
    else:
        assert "onex does not know if your OpenAI key is still there." in said, said
        assert "still in cloud" not in said, said
    assert computer.sent()["dev"] == 0


@pytest.mark.parametrize("why", ["no_cloud_key", "signed_out", "not_there"])
@pytest.mark.parametrize(
    ("page", "note", "left"), [("model", "#pnote", ["b"]), ("config", "#note", [])]
)
async def test_d3_a_removal_says_nothing_about_a_cloud_that_is_not_used(
    computer: Computer, page: str, note: str, left: list[str], why: str
) -> None:
    if why == "no_cloud_key":
        StoreGatewayCredential(onex_home=computer.onex.home / ".onex").clear()
    elif why == "signed_out":
        computer.sign_out()
    else:
        computer.dev.rows.clear()
    async with _page(computer, page) as (app, pilot):
        shown = await _pop_ups_of_removal(app, pilot, left)
        said = f"{_line(app, note)} {' '.join(shown)}"

    assert shown
    assert "removed" in said, said
    assert "cloud" not in said.lower(), said
    assert computer.sent()["dev"] == 0


def _listed(provider: str, _key: str) -> ModelByokModelListing:
    models = tuple(ModelByokListedModel(id=name, name=name) for name in ("a", "b", "c"))
    return ModelByokModelListing(provider=provider, outcome="listed", models=models)


async def _change_ticks(app: OnexTui, pilot: Pilot[int], *models: str) -> None:
    """Enter on OpenAI in /config, a space on each of ``models``, and save."""
    app._list_models = _listed
    app._stored_key = lambda _provider: SecretStr(PLANTED)
    page = app.screen
    assert isinstance(page, ProvidersScreen)
    await _until(pilot, lambda: page.current() == "openai")
    await pilot.press("enter")
    await _until(
        pilot,
        lambda: (
            isinstance(app.screen, ProviderModelsScreen)
            and app.screen._accepted
            and len(app.screen.query_one("#found", ModelTable).entries) == 3
        ),
    )
    rows = app.screen.query_one("#mt-rows", DataTable)
    for model in models:
        rows.move_cursor(row=rows.get_row_index(f"openai\t{model}"))
        await pilot.press("space")
    await pilot.press("ctrl+s")


async def _window_closed(app: OnexTui, pilot: Pilot[int], note: str) -> None:
    await _until(
        pilot,
        lambda: (
            not any(isinstance(s, ProviderModelsScreen) for s in app.screen_stack)
            and bool(app.screen.query(note))
        ),
    )
    await _done(app, pilot)


@pytest.mark.parametrize(
    ("ticks", "here"),
    [(("c",), ["a", "b", "c"]), (("a",), ["b"]), (("c", "a"), ["b", "c"])],
    ids=["add", "remove", "both"],
)
@pytest.mark.parametrize("answer", ["sent", "problem"])
async def test_w1_the_models_window_says_how_the_cloud_part_ended(
    computer: Computer, ticks: tuple[str, ...], here: list[str], answer: str
) -> None:
    computer.models("cloud", "order", "openai")  # onex saw both sides agree
    if answer == "problem":
        computer.dev.refuse_write = (503, {})
    async with _page(computer, "config") as (app, pilot):
        said = _pop_ups(app)
        await _change_ticks(app, pilot, *ticks)
        note = "#pnote" if "c" in ticks else "#note"
        await _window_closed(app, pilot, note)
        page = _line(app, note)

    ended = SAME if answer == "sent" else PROBLEM
    assert f"Saved: {', '.join(ticks)}" in said, said
    assert page.count(ended) == 1, page  # it stays when the toast is gone
    assert _here() == here
    assert _cloud(computer) == (here if answer == "sent" else ["a", "b"])


async def test_w1_a_model_that_fails_its_test_went_to_the_cloud_too(
    computer: Computer,
) -> None:
    commands = _Commands(computer)
    commands.tests = "failed"
    async with _page(computer, "config", commands) as (app, pilot):
        await _change_ticks(app, pilot, "c")
        await _window_closed(app, pilot, "#note")
        page = _line(app, "#note")

    assert _cloud(computer) == ["a", "b", "c"]
    assert SAME in page, page


async def test_w1_of_two_ends_the_last_one_is_told(computer: Computer) -> None:
    """The model that is added gets no clear answer; the removal after it goes through."""
    computer.models("cloud", "order", "openai")  # onex saw both sides agree
    computer.dev.refuse_write = (503, {})

    class Later(_Commands):
        async def capture(
            self, argv: tuple[str, ...], stdin: str | None = None
        ) -> tuple[int, str, str]:
            if argv[:2] == ("models", "remove"):
                computer.dev.refuse_write = None
            return await super().capture(argv, stdin)

    async with _page(computer, "config", Later(computer)) as (app, pilot):
        await _change_ticks(app, pilot, "c", "a")
        await _window_closed(app, pilot, "#pnote")
        page = _line(app)

    assert _here() == _cloud(computer) == ["b", "c"]
    assert SAME in page, page
    assert "may or may not" not in page, page


async def test_w3_the_same_is_not_told_of_an_earlier_change(
    computer: Computer,
) -> None:
    """The added model went there; then the person signs out in another window."""
    computer.models("cloud", "order", "openai")  # onex saw both sides agree

    class SignsOut(_Commands):
        async def capture(
            self, argv: tuple[str, ...], stdin: str | None = None
        ) -> tuple[int, str, str]:
            if argv[:2] == ("models", "remove"):
                computer.sign_out()
            return await super().capture(argv, stdin)

    async with _page(computer, "config", SignsOut(computer)) as (app, pilot):
        await _change_ticks(app, pilot, "c", "a")
        await _window_closed(app, pilot, "#pnote")
        page = _line(app)

    assert (_here(), _cloud(computer)) == (["b", "c"], ["a", "b", "c"])
    assert SAME not in page, page


async def test_w2_a_removal_that_fails_does_not_hide_what_was_sent(
    computer: Computer,
) -> None:
    class Refuses(_Commands):
        async def capture(
            self, argv: tuple[str, ...], stdin: str | None = None
        ) -> tuple[int, str, str]:
            if argv[:2] == ("models", "remove"):
                return 1, "", "Error: no"
            return await super().capture(argv, stdin)

    async with _page(computer, "config", Refuses(computer)) as (app, pilot):
        await _change_ticks(app, pilot, "c", "a")
        await _until(pilot, lambda: _cloud(computer) == ["a", "b", "c"])
        await _until(pilot, lambda: not getattr(app.screen, "_busy", False))
        said = _line(app, "#note")

    assert "Error: no" not in said, said
    assert SAME in said, said


@pytest.mark.parametrize("command", ["add-model", "add"])
@pytest.mark.parametrize("answer", ["sent", "problem"])
async def test_s1_s2_models_saved_from_a_page_say_how_the_cloud_part_ended(
    computer: Computer, monkeypatch: pytest.MonkeyPatch, command: str, answer: str
) -> None:
    if answer == "problem":
        computer.dev.refuse_write = (503, {})
    quiet = model_key_add.store_and_test_key

    def store(*args: Any) -> Any:
        """The stand-in says nothing; the real one says this before its result."""
        args[-1]("Checking that OpenAI lists c for your key.")
        return quiet(*args)

    monkeypatch.setattr(model_key_add, "store_and_test_key", store)
    choice = ModelTuiSetupChoice(
        provider="openai",
        url=None,
        models=("c",),
        key=SecretStr(PLANTED) if command == "add" else None,
    )
    async with _page(computer, "config") as (app, pilot):
        runner = app._runner
        assert isinstance(runner, _Commands)
        page = app.screen
        assert isinstance(page, ProvidersScreen)
        page._run(lambda a: a.apply_setup((choice,)))
        await _until(pilot, lambda: _here() == ["a", "b", "c"])
        await _done(app, pilot)
        said = _line(app, "#note")
        ran = [call[1] for call in runner.calls if call[1:2] == (command,)]

    assert ran == [command]
    assert (SAME if answer == "sent" else PROBLEM) in said, said
    assert "Checking that" not in said, said
    assert "first tried first" not in said, said
    assert PLANTED not in said


async def test_s5_the_reason_of_a_failed_command_reaches_the_page(
    computer: Computer,
) -> None:
    class Refuses(_Commands):
        async def capture(
            self, argv: tuple[str, ...], stdin: str | None = None
        ) -> tuple[int, str, str]:
            if argv[:2] == ("models", "add-model"):
                reason = "Error: OpenAI does not list c for this key."
                return 1, "", "\n".join((*NOISE, reason))
            return await super().capture(argv, stdin)

    choice = ModelTuiSetupChoice(provider="openai", url=None, models=("c",), key=None)
    async with _page(computer, "config", Refuses(computer)) as (app, pilot):
        page = app.screen
        assert isinstance(page, ProvidersScreen)
        page._run(lambda a: a.apply_setup((choice,)))
        await _until(pilot, lambda: "does not list c" in _line(app, "#note"))

    assert _here() == ["a", "b"]


@pytest.fixture(params=[ImportError, SystemExit])
def broken(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """As httpx does with a SOCKS proxy in the environment and no package for it; and a
    library that ends the program."""

    def no_package(_session: object) -> None:
        raise request.param("Using SOCKS proxy, but a package is not installed.")

    monkeypatch.setattr(
        handler_cloud_provider_sync.CloudProviderSession, "http", no_package
    )


CHANGES = pytest.mark.parametrize(
    ("command", "here"),
    [
        (("remove", "openai", "--model", "a"), ["b"]),
        (("remove", "openai"), []),
        (("reorder", "openai", "b", "a"), ["b", "a"]),
        (("first", "openai", "b"), ["b", "a"]),
        (("add", "openai", "--model", "c", "--json"), ["c"]),
    ],
    ids=["remove_model", "remove_key", "reorder", "first", "add"],
)


@CHANGES
def test_b1_a_change_that_worked_is_no_error_when_the_cloud_part_breaks(
    computer: Computer, broken: None, command: tuple[str, ...], here: list[str]
) -> None:
    result = computer.models(*command)

    assert result.exit_code == 0, result.output
    assert _here() == here
    assert result.stderr.splitlines() == [NOT_COMPARED]


@pytest.mark.parametrize(
    ("page", "note", "left"), [("model", "#pnote", ["b"]), ("config", "#note", [])]
)
async def test_b1_the_window_says_removed_and_offers_the_undo(
    computer: Computer, broken: None, page: str, note: str, left: list[str]
) -> None:
    async with _page(computer, page) as (app, pilot):
        await _remove(app, pilot, left)
        said = _line(app, note)
        undone = await _undone(app, pilot, note)

    assert "removed" in said, said
    assert "not removed" not in said, said
    assert NOT_COMPARED in said, said
    assert "put back" in undone, undone
    assert _here() == ["a", "b"]


@pytest.fixture
def unread(monkeypatch: pytest.MonkeyPatch) -> None:
    """The cloud part cannot read the state before the change."""

    def no_lock(_provider: str) -> None:
        raise RuntimeError("the store's lock is gone")

    monkeypatch.setattr(handler_cloud_provider_sync, "stored_key", no_lock)


@CHANGES
def test_b2_a_state_before_that_cannot_be_read_does_not_stop_the_change(
    computer: Computer, unread: None, command: tuple[str, ...], here: list[str]
) -> None:
    result = computer.models(*command)

    assert result.exit_code == 0, result.output
    assert _here() == here
    assert result.stderr.splitlines() == [NOT_COMPARED]


@pytest.mark.parametrize("flag", [(), ("--cloud",)], ids=["asked", "flag"])
def test_b3_the_question_after_an_add_does_not_end_in_a_traceback(
    computer: Computer, broken: None, flag: tuple[str, ...]
) -> None:
    result = computer.models("add", "openai", "--model", "c", *flag)

    assert result.exit_code == len(flag), result.output  # the flag asked for the cloud
    assert result.exception is None or isinstance(result.exception, SystemExit)
    assert _here() == ["c"]
    assert result.stderr.splitlines() == [f"{NOT_COMPARED} Nothing was sent."]


@pytest.mark.parametrize("fault", [RuntimeError, SystemExit])
@pytest.mark.parametrize(
    ("typed", "breaks", "code", "said"),
    [
        ("y\n", "accept", 1, "Your OpenAI key may be saved there."),
        ("n\n", "decline", 0, "Nothing was sent."),
    ],
    ids=["yes", "no"],
)
def test_b6_an_answer_to_the_question_does_not_end_in_a_traceback(
    computer: Computer,
    monkeypatch: pytest.MonkeyPatch,
    fault: type[BaseException],
    typed: str,
    breaks: str,
    code: int,
    said: str,
) -> None:
    """The key is saved here and passed its test. Only what follows the answer breaks."""

    def broken_step(_offers: object, _offer: object) -> None:
        raise fault("the disk is full")

    monkeypatch.setattr(
        handler_cloud_provider_sync.HandlerCloudKeyOffer, breaks, broken_step
    )
    computer.terminal()
    result = computer.models("add", "openai", "--model", "c", typed=typed)

    assert result.exit_code == code, result.output
    assert result.exception is None or isinstance(result.exception, SystemExit)
    assert said in result.output, result.output
    assert "the disk is full" not in result.output, result.output
    assert _here() == ["c"]


def test_b4_the_list_shows_when_the_cloud_part_breaks(
    computer: Computer, broken: None
) -> None:
    result = computer.models("list")

    assert result.exit_code == 0, result.output
    assert "OpenAI" in result.output
    assert "a, b" in result.output
    assert "onex could not compare this list with your cloud." in result.output


def test_b5_an_error_of_the_change_itself_is_told_as_before(
    computer: Computer, unread: None
) -> None:
    result = computer.models("remove", "openai", "--model", "z")

    assert result.exit_code == 1
    assert "Nothing was changed." in result.output
    assert "saved here" not in result.output
    assert _here() == ["a", "b"]


def test_b5_ctrl_c_in_the_cloud_part_still_stops_the_command(
    computer: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    def stopped() -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(handler_cloud_provider_sync, "cloud_model_orders", stopped)

    result = computer.models("remove", "openai", "--model", "a")

    assert result.exit_code == 1
    assert "Aborted!" in result.output
    assert NOT_COMPARED in result.output  # the change itself is made
    assert _here() == ["b"]


async def test_s4_the_window_gets_data_and_a_terminal_plain_lines(
    computer: Computer,
) -> None:
    """Two real onex programs, so that the runner itself tells the command who reads it."""
    home = computer.onex.home
    store = home / ".omninode" / "delegation" / "delegation.sqlite"
    store.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(home / "delegation.sqlite", store)

    first = ("models", "first", "openai", "b")
    code, _, err = await HandlerOnexCommand().capture(first)
    assert code == 0, err
    assert HandlerSetupCloudEnd().handle(err).lines == (SAME,)

    typed = await asyncio.to_thread(
        subprocess.run,
        [*onex_argv(), "models", "reorder", "openai", "a", "b"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert typed.returncode == 0, typed.stderr
    assert SAME in typed.stderr.splitlines()
    assert "{" not in typed.stderr
    assert _cloud(computer) == ["a", "b"]


def test_t1_a_key_kept_after_a_throttled_test_takes_its_models_along(
    computer: Computer, tested: dict[str, str]
) -> None:
    tested["status"] = "throttled"

    result = computer.models("add", "openai", "--model", "c", "--json")

    assert result.exit_code == 1  # as before: the test did not pass
    assert _here() == _cloud(computer) == ["c"]
    assert SAME in result.stderr
    (write,) = computer.dev.heard_of("PATCH")
    assert PLANTED not in write.body


def test_t2_another_key_kept_after_a_throttled_test_changes_no_models_there(
    computer: Computer, tested: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    tested["status"] = "throttled"
    monkeypatch.setattr(
        "omnimarket.cli.cli_secret._read_model_key", lambda _n: PLANTED + "-new"
    )

    result = computer.models("add", "openai", "--model", "c", "--json")

    assert result.exit_code == 1
    assert _here() == ["c"]
    assert _cloud(computer) == ["a", "b"]
    assert computer.sent()["dev"] == 0


@pytest.mark.parametrize(
    ("environment", "start"),
    [
        ("dev", "onex --dev"),
        ("staging", "onex --staging"),
        ("prod", "onex"),
        ("mine", "onex"),
    ],
)
def test_e1_a_named_command_has_only_a_flag_that_onex_takes(
    environment: str, start: str
) -> None:
    said = handler_cloud_provider_sync.why_words(
        EnumCloudSyncWhy.CLOUD_KEY_REFUSED, environment
    )

    assert f"Run: {start} cloud login --api-key-stdin" in said, said
