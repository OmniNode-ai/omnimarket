# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23 review fixes (PR 7450): onex's own words, never another's.

Failure modes, each with a case below:
  T3-F1  a refused ``models test`` / ``models remove-connection`` run with ``--json``
         shows its JSON line, not the ``message`` onex wrote in it.
  T3-F2  a failed model test shows the provider's own sentence, not onex's.
  T3-F3  a failed dashboard action shows a Python or docker line in the pop-up.
  T1-4   a server that answered with no models is said to be unreachable.
"""

from __future__ import annotations

import json
import logging

import pytest

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_tui import ModelTuiSelection
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    Backend,
    app,
    model_entry,
    offline,
    screen_text,
    settle,
)
from tests.unit.nodes.node_onex_setup_effect.test_provider_add_window_omn26620 import (
    _enter,
)

__all__ = ["offline"]
pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

_ONEX_SAYS = "No key is stored for OpenRouter. Add one first."
_REFUSED = json.dumps({"status": "refused", "message": _ONEX_SAYS})
_PROVIDER_REASON = (
    "provider_error: upstream said: shard blue-9 is closed to org-4471 today"
)
_PYTHON_LINE = "ModuleNotFoundError: No module named 'docker'"
_ADDRESS = "http://127.0.0.1:8111"


def _chosen() -> ModelTuiSelection:
    return ModelTuiSelection(entries=(model_entry("labs/local-8-27b"),))


class _Says(Backend):
    """The CLI answering chosen commands with a fixed (code, stdout, stderr)."""

    def __init__(self, answers: dict[tuple[str, ...], tuple[int, str, str]]) -> None:
        super().__init__()
        self.answers = answers

    async def capture(
        self, argv: tuple[str, ...], stdin: str | None = None
    ) -> tuple[int, str, str]:
        for head, answer in self.answers.items():
            if argv[: len(head)] == head:
                self.calls.append(argv)
                return answer
        return await super().capture(argv, stdin)


async def test_t3_f1_a_refused_test_shows_onexs_message_not_its_json() -> None:
    """T3-F1: ``models test --json`` refused: the ``message`` is shown, not the JSON."""
    made = app(_Says({("models", "test"): (1, _REFUSED + "\n", "")}))
    async with made.run_test(size=(140, 44)):
        await made.workers.wait_for_complete()
        shown = str(await made.test_provider("openrouter"))
    assert shown.endswith(_ONEX_SAYS), shown
    assert '{"' not in shown, shown
    assert "refused" not in shown, shown


async def test_t3_f1_a_refused_removal_shows_onexs_message_not_its_json() -> None:
    """T3-F1: ``models remove-connection --json`` refused: the ``message`` is shown."""
    said = "This connection is used by a running task. Try again when it ends."
    refused = json.dumps({"status": "refused", "message": said})
    made = app(_Says({("models", "remove-connection"): (1, refused + "\n", "")}))
    entry = model_entry("aion-labs/aion-3.0").model_copy(
        update={"connection_id": "work"}
    )
    async with made.run_test(size=(140, 44)):
        await made.workers.wait_for_complete()
        shown = str(await made.remove_provider("openrouter", None, entries=[entry]))
    assert shown.endswith(said), shown
    assert '{"' not in shown, shown
    assert "refused" not in shown, shown


async def test_t3_f2_a_failed_model_test_shows_onexs_words_and_logs_the_raw(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """T3-F2: the failed line has onex's sentence; the provider's own goes to the log."""
    row = {"model": "aion-3.0", "status": "failed", "reason": _PROVIDER_REASON}
    with caplog.at_level(logging.WARNING, logger=cli_tui.__name__):
        shown = cli_tui._tested_line("OpenRouter", row).plain
    assert "shard blue-9" not in shown, shown
    assert "org-4471" not in shown, shown
    assert "OpenRouter did not pass the test" in shown, shown
    assert "app" not in shown.lower().split(), shown
    assert "org-4471" in caplog.text, caplog.text


async def test_t3_f2_the_page_test_shows_onexs_words_for_a_failed_model() -> None:
    """T3-F2: ``test_provider`` shows each failed model through the same words."""
    row = {"model": "aion-3.0", "status": "failed", "reason": _PROVIDER_REASON}
    made = app(_Says({("models", "test"): (0, json.dumps(row) + "\n", "")}))
    async with made.run_test(size=(140, 44)):
        await made.workers.wait_for_complete()
        shown = str(await made.test_provider("openrouter"))
    assert "shard blue-9" not in shown, shown
    assert "org-4471" not in shown, shown
    assert "did not pass the test" in shown, shown


async def test_t3_f3_a_failed_dashboard_action_shows_no_python_line(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """T3-F3: a Python line from ``dashboard open`` is logged, never shown."""
    made = app(_Says({("dashboard", "open"): (1, "", _PYTHON_LINE + "\n")}))
    async with made.run_test(size=(140, 44)):
        await made.workers.wait_for_complete()
        with caplog.at_level(logging.WARNING, logger=cli_tui.__name__):
            shown = str(await made.dashboard_action("open"))
    assert "ModuleNotFoundError" not in shown, shown
    assert "docker" not in shown, shown
    assert "Dashboard open did not work" in shown, shown
    assert _PYTHON_LINE in caplog.text, caplog.text


async def test_t3_f3_onexs_own_dashboard_fix_is_still_shown() -> None:
    """T3-F3: the ``fix`` onex wrote in its JSON is its own sentence and stays."""
    fix = "Run the dashboard from a signed-in session."
    answer = json.dumps({"status": "failed", "fix": fix})
    made = app(_Says({("dashboard", "start"): (1, answer + "\n", "")}))
    async with made.run_test(size=(140, 44)):
        await made.workers.wait_for_complete()
        shown = str(await made.dashboard_action("start"))
    assert fix in shown, shown


_EMPTY = json.dumps({"url": _ADDRESS, "status": "ready", "models": []})
_SERVER_ANSWERED = "The server answered, but it lists no models"


async def test_t1_4_key_screen_says_an_answering_server_lists_no_models() -> None:
    """T1-4: ``models discover`` exits 0 with no models: not "check it is running"."""
    made = app(_Says({("models", "discover"): (0, _EMPTY + "\n", "")}), chosen=_chosen)
    async with made.run_test(size=(140, 44)) as pilot:
        await _enter(pilot, made, "local")
        made.screen.query_one("#ks-field").value = _ADDRESS
        await pilot.press("enter")
        await pilot.pause(1.0)
        await settle(pilot, 12)
        flat = " ".join(screen_text(made).split())
    assert _SERVER_ANSWERED in flat, flat
    assert "that the server is running" not in flat, flat


async def test_t1_4_models_page_says_an_answering_server_lists_no_models() -> None:
    """T1-4: the page that lists a saved server's models says the same."""
    made = app(_Says({("models", "discover"): (0, _EMPTY + "\n", "")}))
    async with made.run_test(size=(140, 44)) as pilot:
        await _enter(pilot, made, "local")
        await pilot.pause(1.0)
        await settle(pilot, 12)
        assert type(made.screen).__name__ == "ProviderModelsScreen"
        flat = " ".join(screen_text(made).split())
    assert _SERVER_ANSWERED in flat, flat
    assert "that the server is running" not in flat, flat


async def test_t1_4_an_unreachable_server_is_still_said_to_be_unreachable() -> None:
    """T1-4: a failed ``models discover`` keeps the old, true sentence."""
    made = app(_Says({("models", "discover"): (1, "", "")}), chosen=_chosen)
    async with made.run_test(size=(140, 44)) as pilot:
        await _enter(pilot, made, "local")
        made.screen.query_one("#ks-field").value = _ADDRESS
        await pilot.press("enter")
        await pilot.pause(1.0)
        await settle(pilot, 12)
        flat = " ".join(screen_text(made).split())
    assert "that the server is running" in flat, flat
    assert _SERVER_ANSWERED not in flat, flat
