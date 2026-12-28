# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27629 AC16: after a hosted provider's key passes its test, /config offers to
use it in the cloud too.

The offer runs the shipped ``onex secret register-tenant-key``, here the real command
against a gateway on this machine. Failure modes, written before the code:

  K1  a key that passed its test is never offered for the cloud
  K2  the key is sent without a yes: the default, or esc, sends it
  K3  the key is seen on a command line, on the screen, in a toast or in a log
  K4  a key that did not pass its test, or was not saved, is offered
  K5  a server the person runs is offered: the cloud cannot reach it
  K6  signed out, the key is sent, or nothing says how to use it in the cloud
  K7  a refused key is not said, is said to be lost here too, or is echoed back
  K8  a cloud key the gateway does not accept is blamed on the provider's key
  K9  no cloud key, or one of another environment, sends the key somewhere
  K10 someone who keeps every task on their own models is asked anyway
  K11 the key goes to the cloud without the models it was tested with
  K12 the gateway does not answer, and the page breaks or stays busy
  K13 the refusal is longer than the page has room for, so its end is never seen
  K14 the page says the key is on this computer only after it went to the cloud
  K15 the sign-in ends while the box is open, and a yes still sends the key
  K16 the cloud step breaks, and the key that was saved here is said to have failed
  K17 two keys saved at once, signed out, say the same line twice
  K18 the box asks without saying that a yes changes the whole team's cloud provider
  K19 many tested models push the refusal off a small page
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner
from pydantic import SecretStr
from textual.pilot import Pilot
from textual.widget import Widget
from textual.widgets import OptionList

from omnimarket.cli import cli_secret
from omnimarket.nodes.node_onex_setup_effect.cli_tui import (
    ModelTuiSetupChoice,
    OnexTui,
    ProvidersScreen,
)
from omnimarket.nodes.node_onex_sign_in_effect.handlers import sign_in_environments
from tests.unit.nodes.node_onex_setup_effect import dplus_support as sup
from tests.unit.nodes.node_onex_setup_effect.dplus_support import offline
from tests.unit.nodes.node_onex_setup_effect.test_tui_cloud_sign_in_omn27629 import (
    _cloud_key,
    _sign_in,
    _sign_out,
)

__all__ = ["offline"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

KEY = "sk-canary-" + "z9" * 16
MODELS = (sup.AION2, sup.AION3, "vendor/model-a", "vendor/model-b")
ASK = "Also use this key in the cloud?"
LOGIN = "Sign in with /login to use this key in the cloud too."


@pytest.fixture(autouse=True)
def _no_cloud_offer() -> None:
    """The folder's tests get no offer; these are about it."""


class _Gateway:
    """The one route the command posts to, and what it was sent."""

    def __init__(self) -> None:
        self.bodies: list[dict[str, Any]] = []
        self.status = 201
        self.answer: dict[str, Any] = {"api_key_ref": "ref-1", "status": "active"}
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                size = int(self.headers["content-length"])
                outer.bodies.append(json.loads(self.rfile.read(size)))
                body = json.dumps(outer.answer).encode()
                self.send_response(outer.status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_args: object) -> None:
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class _Backend(sup.Backend):
    """Canned answers for the model commands; the real command for the cloud."""

    async def capture(
        self, argv: tuple[str, ...], stdin: str | None = None
    ) -> tuple[int, str, str]:
        if argv[:1] != ("secret",):
            return await super().capture(argv, stdin)
        self.calls.append(argv)
        self.stdins.append(stdin)
        result = await asyncio.to_thread(
            CliRunner().invoke, cli_secret.secret_group, list(argv[1:]), input=stdin
        )
        return result.exit_code, result.stdout, result.stderr


@pytest.fixture
def gateway(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[_Gateway]:
    """A clean home on DEV, whose gateway is on this machine."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("ONEX_ENV", "dev")
    made = _Gateway()
    shipped = Path(sign_in_environments.__file__).parents[1] / "onex_environments.yaml"
    mine = tmp_path / "environments.yaml"
    mine.write_text(
        shipped.read_text(encoding="utf-8").replace(
            "https://dev.api.omninode.ai", made.url
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("ONEX_ENVIRONMENTS_FILE", str(mine))
    yield made
    made.close()


def _rows(status: str) -> str:
    """What `onex models add --json` prints: a line for each model."""
    rest = {"provider": "openrouter", "status": status}
    if status == "failed":
        rest["reason"] = "http 500"
    return "\n".join(json.dumps({"model": model, **rest}) for model in MODELS)


def _backend(status: str = "passed", *, refuse: bool = False) -> _Backend:
    return _Backend(
        by_command={**sup.replies(), ("models", "add"): _rows(status)},
        fail=(("models", "add"),) if refuse else (),
    )


def _choice(provider: str = "openrouter", url: str | None = None) -> Any:
    return ModelTuiSetupChoice(
        provider=provider, url=url, models=MODELS, key=SecretStr(KEY)
    )


def _seen(app: OnexTui) -> str:
    """Everything on the screen now, toasts included, on one line."""
    words = f"{sup.screen_text(app)} {' '.join(sup.toasts(app))}"
    return " ".join(words.replace("▌", " ").replace("│", " ").split())


async def _until(pilot: Pilot[int], done: Callable[[], bool]) -> None:
    for _ in range(300):
        if done():
            return
        await pilot.pause(0.05)
    raise AssertionError("not seen within 15 seconds")


async def _add(app: OnexTui, pilot: Pilot[int], *choices: Any) -> None:
    """Save a key on the Providers page of /config, as its add window does."""
    await sup.start(pilot)
    await sup.command(pilot, "config")
    await _until(pilot, lambda: isinstance(app.screen, ProvidersScreen))
    page = app.screen
    assert isinstance(page, ProvidersScreen)
    page._run(lambda a: a.apply_setup(choices))


def _asked(app: OnexTui) -> bool:
    return ASK in _seen(app)


async def _done(app: OnexTui, pilot: Pilot[int]) -> None:
    page = app.screen
    await _until(pilot, lambda: not getattr(page, "_busy", False))
    await sup.settle(pilot)


def _sent(backend: _Backend) -> list[tuple[str, ...]]:
    return [c for c in backend.calls if c[:1] == ("secret",)]


async def _yes(app: OnexTui, pilot: Pilot[int]) -> None:
    await _until(pilot, lambda: _asked(app))
    await pilot.press("down", "enter")
    await _until(pilot, lambda: not _asked(app))
    await _done(app, pilot)


@pytest.mark.parametrize("size", [(80, 24), (140, 40)], ids=["80x24", "140x40"])
async def test_k1_k3_k11_yes_sends_the_key_and_its_models_and_shows_no_key(
    size: tuple[int, int],
    gateway: _Gateway,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    _sign_in(tmp_path)
    _cloud_key(tmp_path, gateway.url)
    backend = _backend()
    app = sup.app(backend)
    looks: list[str] = []
    async with app.run_test(size=size, notifications=True) as pilot:
        await _add(app, pilot, _choice())
        await _until(pilot, lambda: _asked(app))
        looks.append(_seen(app))
        (tmp_path / "ask.svg").write_text(app.export_screenshot(), encoding="utf-8")
        await _yes(app, pilot)
        looks.append(_seen(app))
        (tmp_path / "done.svg").write_text(app.export_screenshot(), encoding="utf-8")
        assert "now works in the cloud too" in looks[-1], looks[-1]
        assert "this computer only" not in looks[-1], looks[-1]
    (body,) = gateway.bodies
    assert body["key_value"] == KEY
    assert body["provider"] == "openrouter"
    (added,) = [c for c in backend.calls if c[:2] == ("models", "add")]
    tested = [added[at + 1] for at, part in enumerate(added) if part == "--model"]
    assert body["models"] == tested  # with those the provider had before
    assert len(tested) > len(MODELS)
    assert all(KEY not in " ".join(call) for call in backend.calls)
    assert all(KEY not in look for look in looks)
    assert KEY not in caplog.text
    kept = [p for p in tmp_path.rglob("*") if p.is_file()]
    assert kept  # the pictures at least, so the look below reads something
    assert [p for p in kept if KEY.encode() in p.read_bytes()] == []


@pytest.mark.parametrize("key", ["enter", "escape"])
async def test_k2_not_now_is_the_default_and_sends_nothing(
    key: str, gateway: _Gateway, tmp_path: Path
) -> None:
    _sign_in(tmp_path)
    _cloud_key(tmp_path, gateway.url)
    backend = _backend()
    app = sup.app(backend)
    async with app.run_test(size=(140, 40), notifications=True) as pilot:
        await _add(app, pilot, _choice())
        await _until(pilot, lambda: _asked(app))
        await pilot.press(key)
        await _until(pilot, lambda: not _asked(app))
        await _done(app, pilot)
        assert app.setup_passed
    assert _sent(backend) == []
    assert gateway.bodies == []


@pytest.mark.parametrize("why", ["test_failed", "throttled", "not_saved", "own_server"])
async def test_k4_k5_no_offer_for(why: str, gateway: _Gateway, tmp_path: Path) -> None:
    _sign_in(tmp_path)
    _cloud_key(tmp_path, gateway.url)
    backend = _backend(
        # throttled: saved, but the provider was too busy to pass the test
        {"test_failed": "failed", "throttled": "throttled"}.get(why, "passed"),
        refuse=why == "not_saved",
    )
    choice = (
        _choice("openai_compatible", "https://models.example.test/v1")
        if why == "own_server"
        else _choice()
    )
    app = sup.app(backend)
    async with app.run_test(size=(140, 40), notifications=True) as pilot:
        await _add(app, pilot, choice)
        await _until(
            pilot, lambda: any(c[:2] == ("models", "add") for c in backend.calls)
        )
        await _done(app, pilot)
        assert not app.screen.query(OptionList).filter("#in-cloud-choices")
        assert "cloud too" not in _seen(app)
    assert _sent(backend) == []


@pytest.mark.parametrize(
    ("state", "said"),
    [
        ("signed_out", LOGIN),
        ("no_cloud_key", LOGIN),
        ("other_environment", LOGIN),
        ("own_models_only", None),
    ],
)
async def test_k6_k9_k10_says_what_is_missing_and_sends_nothing(
    state: str,
    said: str | None,
    gateway: _Gateway,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if state != "signed_out":
        _sign_in(tmp_path)
    if state == "other_environment":
        _cloud_key(tmp_path, "https://staging.api.omninode.ai")
    elif state != "no_cloud_key":
        _cloud_key(tmp_path, gateway.url)
    if state == "own_models_only":
        from omnimarket.handlers import model_scope_record

        monkeypatch.setattr(model_scope_record, "only_own_models", lambda: True)
    backend = _backend()
    app = sup.app(backend)
    async with app.run_test(size=(140, 40), notifications=True) as pilot:
        await _add(app, pilot, _choice())
        await _until(
            pilot, lambda: any(c[:2] == ("models", "add") for c in backend.calls)
        )
        await _done(app, pilot)
        seen = _seen(app)
        assert ASK not in seen
        if said is None:
            assert "cloud too" not in seen, seen
        else:
            assert said in seen, seen
        assert app.setup_passed  # the key works here whatever the cloud says
    assert _sent(backend) == []
    assert gateway.bodies == []


@pytest.mark.parametrize(
    ("status", "detail", "reason"),
    [
        (422, f"OpenRouter refused {KEY}", "OpenRouter refused [key]"),
        (
            403,
            "a key can be registered for the signed-in tenant only, " + "and " * 40,
            "a key can be registered for the signed-in tenant only, and…",
        ),
        (500, None, "it had a problem"),
        (401, "unknown key", "DEV refused your cloud key"),
        (0, None, "it did not answer"),
    ],
    ids=["echoes_the_key", "long", "broken", "cloud_key_rejected", "no_answer"],
)
async def test_k7_k8_k12_k13_a_refusal_is_said_and_the_key_still_works_here(
    status: int,
    detail: str | None,
    reason: str,
    gateway: _Gateway,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    _sign_in(tmp_path)
    _cloud_key(tmp_path, gateway.url)
    gateway.status, gateway.answer = status, {"detail": detail} if detail else {}
    if not status:
        gateway.close()
    app = sup.app(_backend())
    async with app.run_test(size=(80, 24), notifications=True) as pilot:
        await _add(app, pilot, _choice())
        await _yes(app, pilot)
        seen = _seen(app)
        assert f"The cloud did not take your OpenRouter key: {reason[:9]}" in seen
        await pilot.press("escape")  # an error stays up until esc; then the page
        await _until(pilot, lambda: not sup.toasts(app))
        page = _seen(app)
        (tmp_path / "refused.svg").write_text(app.export_screenshot(), encoding="utf-8")
        dot = "" if reason.endswith("…") else "."
        line = f"The cloud did not take your OpenRouter key: {reason}{dot}"
        assert f"{line} It still works on this computer." in page, page
        assert "now works in the cloud too" not in seen
        assert KEY not in seen
        assert "onex cloud login" not in seen  # a page names pages, not commands
        assert app.setup_passed
    assert KEY not in caplog.text
    if status == 422:  # the gateway's words are in the log, without the key
        assert "OpenRouter refused [key]" in caplog.text


async def test_k15_a_sign_out_while_the_box_is_open_sends_nothing(
    gateway: _Gateway, tmp_path: Path
) -> None:
    _sign_in(tmp_path)
    _cloud_key(tmp_path, gateway.url)
    backend = _backend()
    app = sup.app(backend)
    async with app.run_test(size=(140, 40), notifications=True) as pilot:
        await _add(app, pilot, _choice())
        await _until(pilot, lambda: _asked(app))
        _sign_out(tmp_path)
        await _yes(app, pilot)
        assert LOGIN in _seen(app), _seen(app)
    assert _sent(backend) == []
    assert gateway.bodies == []


async def test_k16_a_broken_cloud_step_leaves_the_saved_key_as_it_is(
    gateway: _Gateway, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _sign_in(tmp_path)
    _cloud_key(tmp_path, gateway.url)
    backend = _backend()
    real = backend.capture

    async def capture(
        argv: tuple[str, ...], stdin: str | None = None
    ) -> tuple[int, str, str]:
        if argv[:1] == ("secret",):
            raise OSError("onex could not start")
        return await real(argv, stdin)

    monkeypatch.setattr(backend, "capture", capture)
    app = sup.app(backend)
    async with app.run_test(size=(140, 40), notifications=True) as pilot:
        await _add(app, pilot, _choice())
        await _yes(app, pilot)
        seen = _seen(app)
        assert "Could not add" not in seen, seen
        assert "it had a problem. It still works on this computer." in seen, seen
        assert app.setup_passed


async def test_k17_two_keys_saved_signed_out_say_the_line_once(
    gateway: _Gateway, tmp_path: Path
) -> None:
    app = sup.app(_backend())
    async with app.run_test(size=(140, 40), notifications=True) as pilot:
        await _add(app, pilot, _choice(), _choice("openai"))
        await _until(pilot, lambda: LOGIN in _seen(app))
        await _done(app, pilot)
        assert _seen(app).count(LOGIN) == 1, _seen(app)
    assert gateway.bodies == []


@pytest.mark.parametrize("size", [(80, 24), (140, 40)], ids=["80x24", "140x40"])
async def test_k18_the_box_says_that_a_yes_is_for_the_whole_team(
    gateway: _Gateway, tmp_path: Path, size: tuple[int, int]
) -> None:
    """The cloud keeps one provider per team, so a yes moves everybody's cloud tasks."""
    _sign_in(tmp_path)
    _cloud_key(tmp_path, gateway.url)
    app = sup.app(_backend())
    async with app.run_test(size=size, notifications=True) as pilot:
        await _add(app, pilot, _choice())
        await _until(pilot, lambda: _asked(app))
        box = " ".join(sup.screen_text(app).replace("│", " ").split())
        assert (
            f"{ASK} Tasks you send to OmniNode Cloud can then use your OpenRouter "
            "models. This becomes the provider for your team's cloud tasks. "
        ) in box, box
        choices = app.screen.query_one(OptionList)
        rows = [str(option.prompt) for option in choices.options]
        assert "Not now" in rows[0]
        assert "Yes, use it in the cloud too" in rows[1]
        assert choices.highlighted == 0
        # The look of the box, the same for each question that is asked this way.
        box = choices.parent
        assert isinstance(box, Widget)
        assert box.styles.border.top[0] == "round"
        assert box.region.x == 1
        assert app.screen.size.height - box.region.bottom == 1  # at the bottom
        assert box.region.width == app.screen.size.width - 2
        assert not choices.styles.border
        assert choices.region.height == 2
        await pilot.press("escape")
        await _done(app, pilot)
    assert gateway.bodies == []


async def test_k19_a_refusal_is_not_pushed_off_a_small_page_by_many_models(
    gateway: _Gateway, tmp_path: Path
) -> None:
    """The page shows only the top of a long outcome at 80x24."""
    _sign_in(tmp_path)
    _cloud_key(tmp_path, gateway.url)
    gateway.status, gateway.answer = 422, {"detail": "wrong key"}
    rows = _rows("passed").splitlines()[0]
    many = "\n".join(rows.replace(MODELS[0], f"vendor/model-{n}") for n in range(20))
    backend = _Backend(by_command={**sup.replies(), ("models", "add"): many})
    app = sup.app(backend)
    async with app.run_test(size=(80, 24), notifications=True) as pilot:
        await _add(app, pilot, _choice())
        await _yes(app, pilot)
        await pilot.press("escape")
        await _until(pilot, lambda: not sup.toasts(app))
        page = _seen(app)
        assert "The cloud did not take your OpenRouter key: wrong key." in page, page
