# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The result line of a task says where its text went (OMN-26620 AC218).

Failure modes, listed before the code:

P1  the text went to another computer and the line says it stayed here: to a server in the
    network, or to a provider that was asked before the model that answered
P2  this computer's own address reads as another computer
P3  a name that cannot be looked up holds the result up, or counts as this computer
P4  a provider that never got the text is said to have it
P5  the line leaves the place out where there is little room, or cuts off the end of the
    model's name, which tells two models apart
P6  a place is claimed although the result names none
"""

from __future__ import annotations

import ipaddress
import json
import socket
import threading
import time

import pytest

from omnimarket.nodes.node_onex_setup_effect.cli_tui import (
    ModelTuiSelection,
    ModelTuiStatus,
)
from omnimarket.nodes.node_onex_setup_effect.handlers.text_place import place_of
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    FixedSelectionTui,
    _root,
    model_entry,
    no_usage,
    offline,
    screen_text,
    settle,
    until,
)
from tests.unit.nodes.node_onex_setup_effect.test_conversation_omn26620_a30 import (
    _Models,
    models,
)

pytestmark = pytest.mark.unit

__all__ = ["models", "offline", "pytestmark"]

SMALL, LARGE = (80, 24), (130, 38)
#: Addresses of the kinds a home, an office and a tailnet use.
HOME = str(ipaddress.IPv4Address((10 << 24) + 9))
SHARED = str(ipaddress.IPv4Address((100 << 24) + (64 << 16) + 9))
OUTSIDE = "1.1.1.1"
#: What some VPN programs answer for every name: it says nothing about the server.
STAND_IN = str(ipaddress.IPv4Address((198 << 24) + (18 << 16) + 9))
#: What each name is looked up as; any other cannot be found.
NAMES = {
    "gpu-box.office.example.com": HOME,
    "llm.example.com": OUTSIDE,
    "this-laptop": "127.0.1.1",
    "llm.behind-a-vpn.example.com": STAND_IN,
}


@pytest.fixture(autouse=True)
def names(monkeypatch: pytest.MonkeyPatch) -> None:
    real = socket.getaddrinfo

    def look(host: str, *args: object, **named: object) -> object:
        try:
            ipaddress.ip_address(host)
        except ValueError:
            if host != "localhost" and host not in NAMES:
                raise socket.gaierror(8, "not known") from None
        return real(NAMES.get(host, host), *args, **named)

    monkeypatch.setattr(socket, "getaddrinfo", look)


@pytest.mark.parametrize(
    ("host", "place"),
    [
        ("localhost", "here"),
        ("127.0.0.1", "here"),
        ("::1", "here"),
        ("::", "here"),
        ("this-laptop", "here"),
        (HOME, "network"),
        (SHARED, "network"),
        ("fd00::9", "network"),
        ("gpu-box.office.example.com", "network"),
        (OUTSIDE, "outside"),
        ("llm.example.com", "outside"),
        ("llm.behind-a-vpn.example.com", "outside"),
        # None of these can be looked up: the first two can only be in the own network.
        ("gpu-box", "network"),
        ("gpu-box.local", "network"),
        ("llm.gone.example.com", "outside"),
        ("a" * 80 + ".example.com", "outside"),
    ],
)
def test_ac218_an_address_says_where_it_is(host: str, place: str) -> None:
    """P1, P2, P3."""
    assert place_of(host) == place


def test_ac218_of_several_addresses_the_farthest_is_said(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1: nobody knows which one of them was used."""
    found = [(0, 0, 0, "", (one, 0)) for one in ("127.0.0.1", HOME, OUTSIDE)]
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_, **__: found)
    assert place_of("llm.example.com") == "outside"
    del found[-1]
    assert place_of("llm.example.com") == "network"


def test_ac218_an_address_of_this_computer_is_here() -> None:
    """P2."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as way_out:
        try:
            way_out.connect((OUTSIDE, 9))  # finds the way, sends nothing
        except OSError:
            pytest.skip("this computer has no network")
        own = way_out.getsockname()[0]
    assert place_of(own) == "here"


def test_ac218_a_name_that_takes_long_is_judged_by_its_form(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P3."""
    over = threading.Event()
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_, **__: over.wait(30) and [])
    began = time.monotonic()
    try:
        assert place_of("gpu-box") == "network"
        assert place_of("llm.example.com") == "outside"
        assert time.monotonic() - began < 5
    finally:
        over.set()


class _Onex(_Models):
    """onex whose every answer comes with ``result``."""

    def __init__(self, **result: object) -> None:
        super().__init__()
        self.result = result

    async def capture(
        self, argv: tuple[str, ...], stdin: object = None
    ) -> tuple[int, str, str]:
        code, out, err = await super().capture(argv, stdin)
        if argv[:1] == ("delegate",) and not code:
            document = json.loads(out)
            document["result"] |= self.result
            out = json.dumps(document)
        return code, out, err


def _at(host: str, provider: str = "", **failed: object) -> dict[str, object]:
    """A model that was asked, as the result of a task names it."""
    return {"host": host, "provider_id": provider or f"host:{host}", **failed}


NO_CREDIT = {"failure_class": "rate_limited", "http_status": 429}
OFF = {
    "failure_class": "model_unavailable",
    "error_message": "endpoint https://openrouter.ai/api failed health probe",
}
NO_KEY = {"failure_class": "provider_credential_missing"}
TOO_LONG = {
    "failure_class": "context_too_large",
    "input_tokens_measured": 9_000,
    "input_token_budget": 8_000,
}
ANSWERED_HERE = _at("127.0.0.1")


async def _finished(onex: _Onex, size: tuple[int, int]) -> list[str]:
    """The rows of the screen once a task is done."""

    async def status() -> ModelTuiStatus:
        return ModelTuiStatus(models=2, runnable_models=2, delegation="off")

    async def nothing_used() -> object:
        return no_usage()

    entries = (
        model_entry("house-model:8b", provider="local", status="ready"),
        model_entry("gpt-large", provider="openai", status="ready"),
    )
    app = FixedSelectionTui(
        chosen=lambda: ModelTuiSelection(entries=entries),
        root=_root,
        runner=onex,
        load_status=status,
        load_usage=nothing_used,
    )
    async with app.run_test(size=size) as pilot:
        await settle(pilot, 6)
        await pilot.press(*"hello", "enter")
        assert await until(pilot, lambda: "✓ Done" in screen_text(app)), screen_text(
            app
        )
        return screen_text(app).splitlines()


@pytest.mark.parametrize("size", [SMALL, LARGE])
@pytest.mark.parametrize(
    ("asked", "words"),
    [
        ([ANSWERED_HERE], "on this computer"),
        ([_at(HOME)], "in your network"),
        ([_at("gpu-box.office.example.com")], "in your network"),
        ([_at("openrouter.ai", "openrouter")], "sent to OpenRouter"),
        ([_at("api.openai.com")], "sent to OpenAI"),
        ([_at("llm.gone.example.com")], "sent to llm.gone.example.com"),
        ([_at(HOME, **NO_CREDIT), ANSWERED_HERE], "in your network"),
        (
            [_at("openrouter.ai", "openrouter", **NO_CREDIT), ANSWERED_HERE],
            "sent to OpenRouter",
        ),
        (
            [_at("api.openai.com", **NO_CREDIT), _at("openrouter.ai", "openrouter")],
            "sent to OpenAI and OpenRouter",
        ),
        (
            [
                _at("api.openai.com", **NO_CREDIT),
                _at("llm.gone.example.com", **NO_CREDIT),
                _at("openrouter.ai", "openrouter"),
            ],
            "sent to OpenAI and 2 more",
        ),
        (
            [_at("openrouter.ai", "openrouter", **OFF), ANSWERED_HERE],
            "on this computer",
        ),
        (
            [_at("openrouter.ai", "openrouter", **NO_KEY), ANSWERED_HERE],
            "on this computer",
        ),
        (
            [_at("openrouter.ai", "openrouter", **TOO_LONG), ANSWERED_HERE],
            "on this computer",
        ),
    ],
)
async def test_ac218_the_result_line_says_where_the_text_went(
    models: _Models,
    asked: list[dict[str, object]],
    words: str,
    size: tuple[int, int],
) -> None:
    """P1, P3, P4."""
    rows = await _finished(_Onex(attempts=asked), size)
    (line,) = (row for row in rows if "✓ Done" in row)
    assert f"·  {words}" in line or f"· {words}" in line, "\n".join(rows)


async def test_ac218_a_result_without_an_address_claims_no_place(
    models: _Models,
) -> None:
    """P6."""
    rows = await _finished(_Onex(attempts=[{"model_id": "house-model:8b"}]), SMALL)
    (line,) = (row for row in rows if "✓ Done" in row)
    for words in ("this computer", "network", "sent to", "Local"):
        assert words not in line, line


async def test_ac218_a_long_name_keeps_its_ends_and_the_place(models: _Models) -> None:
    """P5."""
    name = "a-lab/large-model-" + "with-a-long-name-" * 3 + "8bit"
    onex = _Onex(attempts=[_at("llm.gone.example.com")], model_name=name)
    rows = await _finished(onex, SMALL)
    (line,) = (row for row in rows if "✓ Done" in row)
    assert "sent to llm.gone.example.com" in line, line
    model = line.split(" · ")[1]
    assert model.startswith("a-l"), line
    assert model.endswith("bit"), line
    assert "…" in model, line
    assert " s ·" in line, line
