# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23 item 1 (AC113): a failed task is one plain sentence.

Failure modes this catches: the provider's own text reaching the screen (once
with part of a key in it), delegation's internal codes (every_rung_failed,
no_rung_reachable) shown as the reason, an "exit N" line under the failure (an
"exit 0" when the CLI returned no answer), and a sentence with no fix in it.
"""

from __future__ import annotations

import json
import logging

import pytest

from omnimarket.nodes.node_onex_setup_effect.cli_tui import OnexTui
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import (
    _log_text,
    _root,
    _Runner,
    _status,
)

_KEY_401 = (
    "Error code: 401 - {'error': {'message': 'Incorrect API key provided: "
    "sk-proj-AbCd****WXyz. You can find your API key at "
    "https://platform.openai.com/account/api-keys.', 'type': "
    "'invalid_request_error', 'code': 'invalid_api_key'}}"
)


def _failed(reason: str) -> str:
    return json.dumps(
        {
            "status": "failed",
            "result": {
                "terminal_payload": {
                    "status": "failed",
                    "terminal_failure_reason": reason,
                }
            },
        }
    )


async def _shown(runner: _Runner) -> tuple[str, list[str]]:
    app = OnexTui(root=_root, runner=runner, load_status=_status)
    async with app.run_test() as pilot:
        for key in "hi":
            await pilot.press(key)
        await pilot.press("enter")
        for _ in range(6):
            await pilot.pause()
        toasts = [str(n.message) for n in app._notifications]
        return _log_text(app), toasts


def _no_internals(text: str) -> None:
    for word in (
        "sk-proj",
        "Error code",
        "invalid_api_key",
        "every_rung_failed",
        "no_rung_reachable",
        "exit 0",
        "exit 1",
        "delegation failed",
    ):
        assert word not in text, f"{word!r} reached the screen:\n{text}"


async def test_a_refused_key_says_so_and_the_fix_never_the_providers_text(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING)
    text, toasts = await _shown(
        _Runner([], code=1, captured=_failed(f"every_rung_failed: {_KEY_401}"))
    )
    _no_internals(text + "\n".join(toasts))
    assert (
        "✗ The task did not run: the key was refused. Change it on Providers "
        # Amended 2026-12-06 (OMN-26620 Amendment 23, item 1): ctrl+k does
        # Amended 2026-12-06 (OMN-26620, operator ruling: /config and /model only): the command is /config or /model; /providers and /models are no longer commands.
        # nothing on the home screen; the command that works is /config.
        # Amended 2026-12-06 (OMN-26620, operator ruling: /config and /model only): the command is /config or /model; /providers and /models are no longer commands.
        "(/config), then run the task again."
    ) in text
    # The provider's own words go to the log only.
    assert "Incorrect API key provided" in caplog.text


async def test_every_model_failing_names_no_internal_code() -> None:
    text, toasts = await _shown(
        _Runner(
            [],
            code=1,
            captured=_failed("every_rung_failed: all 3 rungs failed"),
            errors="onex delegate failed",
        )
    )
    _no_internals(text + "\n".join(toasts))
    assert (
        "✗ The task did not run: every model failed. Press t on Models "
        # Amended 2026-12-06 (OMN-26620 Amendment 23, item 6): name the command.
        # Amended 2026-12-06 (OMN-26620, operator ruling: /config and /model only): the command is /config or /model; /providers and /models are no longer commands.
        "(/model) to see which one to fix, then run the task again."
    ) in text


async def test_no_model_reachable_says_so_with_a_fix() -> None:
    text, toasts = await _shown(
        _Runner([], code=1, captured=_failed("no_rung_reachable: health probe failed"))
    )
    _no_internals(text + "\n".join(toasts))
    assert "✗ The task did not run: no model could be reached." in text
    assert "Press t on Models" in text


async def test_an_empty_answer_with_exit_0_says_the_model_gave_none() -> None:
    empty = json.dumps({"result": {"response": "", "model_name": "Local-8-27B"}})
    text, toasts = await _shown(_Runner([], code=0, captured=empty))
    _no_internals(text + "\n".join(toasts))
    assert (
        # Amended 2026-12-06 (OMN-26620 Amendment 23, item 6): name the command.
        # Amended 2026-12-06 (OMN-26620, operator ruling: /config and /model only): the command is /config or /model; /providers and /models are no longer commands.
        "✗ Local-8-27B gave no answer. Press t on Models (/model) to test it, "
        "or try again."
    ) in text


async def test_the_toast_says_the_same_plain_sentence() -> None:
    _, toasts = await _shown(
        _Runner([], code=1, captured=_failed(f"every_rung_failed: {_KEY_401}"))
    )
    assert any("the key was refused" in t for t in toasts), toasts
    _no_internals("\n".join(toasts))
