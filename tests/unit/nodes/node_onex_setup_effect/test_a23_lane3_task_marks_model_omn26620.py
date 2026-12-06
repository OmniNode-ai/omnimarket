# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23, item 3 (AC115): a task that fails because its key was
refused, or its server could not be reached, marks that model Not working.

Failure modes:
  T3a  a refused key is said in the log but the model stays "ready" on the pages.
  T3b  a rate limit (429) marks the model, so a busy minute switches it off.
  T3c  the provider's own text, or a key, is written into the record.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from omnimarket.inference.local_byok_credential_adapter import (
    local_byok_key_test_failed,
    local_model_tests_path,
    register_local_byok_credential,
)
from omnimarket.nodes.node_onex_setup_effect.cli_tui import ModelTuiStatus, OnexTui
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    AION3,
    offline,
    selection,
    settle,
)
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import _root, _Runner

__all__ = ["offline"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]


@pytest.fixture(autouse=True)
def _own_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The suite's shared secret-store folder also holds model_tests.json, which
    every test would read; this test has a folder of its own."""
    monkeypatch.setattr(
        "omnimarket.inference.local_byok_credential_adapter.default_evidence_db_path",
        lambda: tmp_path / "store" / "delegation.sqlite",
    )


KEY_FRAGMENT = "sk-or-v1-AbCdEf0123"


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


async def _status() -> ModelTuiStatus:
    return ModelTuiStatus(model=AION3, models=4, delegation="off")


async def _fail_with(reason: str) -> dict[str, Any]:
    """Run one task that fails with ``reason``; the record the TUI left."""
    register_local_byok_credential(
        "openrouter", "sk-or-v1-" + "k" * 48, models=(AION3,)
    )
    runner = _Runner([], code=1, captured=_failed(reason))
    app = OnexTui(root=_root, runner=runner, load_status=_status)

    async def load_selection() -> Any:
        app._selection = selection()
        return app._selection

    app.load_selection = load_selection  # type: ignore[method-assign]
    async with app.run_test(size=(120, 34)) as pilot:
        app._selection = selection()
        for key in "hi":
            await pilot.press(key)
        await pilot.press("enter")
        await settle(pilot, 16)
    path = local_model_tests_path()
    return json.loads(path.read_text()) if path.exists() else {}


async def test_a_refused_key_marks_its_model_not_working() -> None:
    record = await _fail_with(
        f"every_rung_failed: Error code: 401 - Incorrect API key provided: {KEY_FRAGMENT}"
    )
    mark = record[f"model:openrouter:{AION3}"]
    assert mark["status"] == "failed"
    assert KEY_FRAGMENT not in json.dumps(record)
    assert "401" not in json.dumps(record)
    assert local_byok_key_test_failed("openrouter")  # routing agrees


async def test_an_unreachable_server_marks_its_model_not_working() -> None:
    record = await _fail_with("no_rung_reachable: connection refused")
    assert record[f"model:openrouter:{AION3}"]["status"] == "failed"


async def test_a_rate_limit_marks_nothing() -> None:
    """T3b."""
    record = await _fail_with("every_rung_failed: HTTP 429 rate limit exceeded")
    assert record == {}
