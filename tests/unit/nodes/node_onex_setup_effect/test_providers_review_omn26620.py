# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The faults an independent review found on Providers (OMN-26620 AC63-AC68).

The operator 2026-12-04: "hot keys use should be standard and terminology also
standard". One test per finding that lives on the page:

  R1  (finding 1) `t` asks for one model, not every model.
  R3  (finding 3) a named connection's recorded verdicts are ignored.
  R6  (finding 6) a refused key reads as an unexplained failure.
  R7  (finding 7) `r` starts a search instead of refreshing.
  R8  (finding 8) the ? keys window describes other controls.
  R9  (finding 9) a long test result is cut at 80x24.
  R10 (finding 10) a retest says the model "was added".
  R11 (finding 11) the key window says "check" and "Server URL".
  R12 (finding 12) `k` on a local server says it is not set up.
"""

from __future__ import annotations

import json

import pytest
from textual.widgets import Input

from omnimarket.handlers.model_catalog import ModelsDevIndex
from omnimarket.nodes.node_onex_setup_effect.cli_tui import selected_models
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
    tui_design,
)
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    AION2,
    Backend,
    app,
    command,
    model_entry,
    offline,
    one,
    replies,
    screen_text,
    selection,
    settle,
    start,
    text_in,
)

__all__ = ["offline"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

WIDE, NARROW = (120, 34), (80, 24)
_INDEX = ModelsDevIndex(
    models={}, fetched_at="2026-12-04T00:00:00+00:00", stale=False, error=None
)
_URL = "http://192.0.2.10:8000"


def _tested(status: str, model: str = AION2, reason: str | None = None) -> str:
    return json.dumps({"status": status, "model": model, "reason": reason})


async def _go_to(pilot, the_app, key: str) -> None:
    table = one(the_app, "#providers")
    row = [str(k.value) for k in table.rows].index(key)
    table.move_cursor(row=row)
    table.focus()
    await settle(pilot)


async def _open(pilot, the_app, key: str = "openrouter") -> None:
    await start(pilot)
    await command(pilot, "config")
    await _go_to(pilot, the_app, key)


def _backend(said: str) -> Backend:
    answers = replies()
    answers[("models", "test")] = said
    return Backend(by_command=answers)


async def test_t_tests_every_model() -> None:
    """R1."""
    backend = _backend(_tested("passed"))
    the_app = app(backend)
    async with the_app.run_test(size=WIDE) as pilot:
        await _open(pilot, the_app)
        await pilot.press("t")
        await settle(pilot, 20)
    asked = [c for c in backend.calls if c[:2] == ("models", "test")]
    assert asked == [("models", "test", "openrouter", "--each-model", "--json")]


def _connected():
    connection = {
        "connection_id": "lab",
        "provider": "local",
        "url": _URL,
        "models": ["alpha", "beta"],
    }
    proofs = [
        {
            "model": "alpha",
            "status": "passed",
            "endpoint": f"{_URL}/v1/chat/completions",
        },
        {
            "model": "beta",
            "status": "failed",
            "endpoint": f"{_URL}/v1/chat/completions",
            "reason": "request timed out",
        },
    ]
    return selected_models([], [connection], _INDEX, tests=proofs)


async def test_named_connection_shows_its_verdicts_and_tests_itself() -> None:
    """R3."""
    answers = replies()
    answers[("models", "test-connection")] = json.dumps(
        {"status": "ready", "tests": [{"model": "alpha", "status": "passed"}]}
    )
    backend = Backend(by_command=answers)
    the_app = app(backend, chosen=_connected)
    async with the_app.run_test(size=WIDE) as pilot:
        await _open(pilot, the_app, "local")
        details = " ".join(
            text_in(the_app, one(the_app, "#details-panel")).replace("│", " ").split()
        )
        assert "1 of 2 not working" in details, details
        assert "beta: it did not answer in time." in details, details
        assert "your server on 192.0.2.10" in details, details
        await pilot.press("t")
        await settle(pilot, 20)
    assert ("models", "test-connection", "lab", "--yes", "--json") in backend.calls
    assert not [c for c in backend.calls if c[:2] == ("models", "test")]


@pytest.mark.parametrize(
    "reason",
    [
        "invalid_api_key",
        "Incorrect API key provided",
        "auth_failed: pinned_backend_failed: Delegation refused: credential_rejected",
    ],
)
async def test_a_refused_key_is_said(reason: str) -> None:
    """R6."""

    def chosen():
        entry = model_entry(AION2, status="failed")
        entry = entry.model_copy(update={"status_reason": reason})
        return selection().model_copy(update={"entries": (entry,), "first": None})

    the_app = app(chosen=chosen)
    async with the_app.run_test(size=WIDE) as pilot:
        await _open(pilot, the_app)
        row = [str(c) for c in one(the_app, "#providers").get_row("openrouter")]
        assert row[-1] == "● Key refused", row


@pytest.mark.parametrize("size", [WIDE, NARROW])
async def test_r_refreshes(size: tuple[int, int]) -> None:
    """R7."""
    reads: list[int] = []

    def chosen():
        reads.append(1)
        return selection()

    the_app = app(chosen=chosen)
    async with the_app.run_test(size=size) as pilot:
        await _open(pilot, the_app)
        before = len(reads)
        await pilot.press("r")
        await settle(pilot, 12)
        assert one(the_app, "#provider-search").value == ""
        assert one(the_app, "#providers").has_focus
        assert len(reads) > before


async def test_search_still_takes_an_r_once_typing() -> None:
    """R7 control."""
    the_app = app()
    async with the_app.run_test(size=WIDE) as pilot:
        await _open(pilot, the_app)
        await pilot.press("g", "r")
        await settle(pilot)
        assert one(the_app, "#provider-search").value == "gr"
        assert isinstance(the_app.focused, Input)


def test_keys_window_says_what_providers_keys_do() -> None:
    """R8."""
    group = next(g for g in tui_design().keys if g.title == "Providers")
    rows = dict(group.rows)
    assert rows["enter"] == "open its models, or add it", rows
    assert rows["r"] == "refresh", rows
    assert rows["t"] == "test its models", rows


@pytest.mark.parametrize("size", [WIDE, NARROW])
async def test_a_result_is_read_whole(size: tuple[int, int]) -> None:
    """R9."""
    long_name = "org/" + "very-long-model-name-" * 4 + "instruct-v2"
    reason = "the model server closed the connection before returning " * 3
    the_app = app(_backend(_tested("failed", long_name, reason)))
    async with the_app.run_test(size=size) as pilot:
        await _open(pilot, the_app, "local")
        await pilot.press("t")
        await settle(pilot, 20)
        note = one(the_app, "#note")
        # It sits in the Details, which scroll, and not in the list's last rows.
        assert one(the_app, "#details-scroll") in note.ancestors
        shown = text_in(the_app, one(the_app, "#details-panel")).replace("│", " ")
        assert " ".join(str(note.render()).split()) in " ".join(shown.split()), shown
        listed = text_in(the_app, one(the_app, "#providers-panel")).splitlines()
        # Amended 2026-12-23 (OMN-26620 AC192): at 80x24 the list has no blank last row.
        assert size == NARROW or not listed[-2].strip(" │"), listed


_EVERY = "Tested every model of OpenRouter."


@pytest.mark.parametrize(
    ("status", "reason", "said"),
    [
        ("passed", None, _EVERY),
        ("failed", "HTTP 400", f"{_EVERY} 1 did not pass: press t to try again."),
        (
            "failed",
            "HTTP 401",
            # Amended 2026-12-06 (OMN-26620, operator ruling: /config and /model only): the menu and every hint name /config and /model, not /providers or /models.
            f"{_EVERY} Key refused: change the key on Providers (/config).",
        ),
        ("throttled", "HTTP 429", f"{_EVERY} 1 did not pass: press t to try again."),
    ],
)
async def test_a_retest_does_not_say_added(
    status: str, reason: str | None, said: str
) -> None:
    """R10: the words the Models page says for the same test."""
    the_app = app(_backend(_tested(status, reason=reason)))
    async with the_app.run_test(size=WIDE) as pilot:
        await _open(pilot, the_app)
        await pilot.press("t")
        await settle(pilot, 20)
        note = " ".join(str(one(the_app, "#note").render()).split())
        assert note == said, note
        shown = screen_text(the_app)
        assert "was added" not in shown, shown
        assert "HTTP" not in shown, shown


async def test_a_test_with_no_answer_shows_no_raw_error() -> None:
    """R10."""
    the_app = app(_backend("Traceback: boom"))
    async with the_app.run_test(size=WIDE) as pilot:
        await _open(pilot, the_app)
        await pilot.press("t")
        await settle(pilot, 20)
        note = " ".join(str(one(the_app, "#note").render()).split())
        assert note == "OpenRouter could not be tested. Press t to try again.", note
        assert "boom" not in screen_text(the_app)


def test_the_key_window_words() -> None:
    """R11."""
    words = tui_design().words
    for key in ("key_checking", "key_unchecked"):
        assert "check" not in words[key], words[key]
    assert "can still continue" not in words["key_unchecked"]
    for key in ("url_placeholder", "url_box"):
        assert "URL" not in words[key], words[key]
        assert words[key].startswith("Address"), words[key]


async def test_k_on_a_local_server_says_it_needs_no_key() -> None:
    """R12."""
    the_app = app()
    async with the_app.run_test(size=WIDE) as pilot:
        await _open(pilot, the_app, "local")
        await pilot.press("k")
        await settle(pilot)
        note = " ".join(str(one(the_app, "#note").render()).split())
        # Amended 2026-12-06 (operator: key names lowercase in sentences too).
        assert note == "Local Provider needs no key. Press enter to open its models.", (
            note
        )
        assert type(the_app.screen).__name__ == "ProvidersScreen"
