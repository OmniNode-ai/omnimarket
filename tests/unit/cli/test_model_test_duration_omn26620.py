# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC33 (OMN-26620): a model test records how long the model took to answer.

Failure modes:
  TD1  no time is recorded, or zero is.
  TD2  a test saved before this change shows a made-up time.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from omnimarket.nodes.node_model_setup_effect.handlers import handler_model_setup
from omnimarket.nodes.node_model_setup_effect.models.model_model_setup_result import (
    ModelModelTestResult,
)

pytestmark = pytest.mark.unit


def _handler(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, measured: bool
) -> handler_model_setup.HandlerModelSetup:
    """A handler whose run spends 300 ms starting and 300 ms in the model; the
    receipt it writes measures the model's part, as a real run's does."""
    receipt = tmp_path / "receipt.json"

    def slow(backend_id: str, **_: object) -> tuple[int, str, str]:
        time.sleep(0.3)  # startup: not the model's time
        asked = time.monotonic()
        time.sleep(0.3)  # the model answering
        answered = round((time.monotonic() - asked) * 1000)
        metrics = {"latency_ms": answered} if measured else {}
        receipt.write_text(
            json.dumps(
                {
                    "status": "success",
                    "backend_id": "byok-openrouter",
                    "model": "vendor/model",
                    "receipt": {"result": {"metrics": metrics}},
                }
            )
        )
        return 0, "", f"artifacts {receipt}"

    handler = handler_model_setup.HandlerModelSetup(run_delegation=slow)
    monkeypatch.setattr(handler, "backend_for", lambda _provider: "byok-openrouter")
    monkeypatch.setattr(handler, "is_set_up", lambda _provider: True)
    monkeypatch.setattr(handler, "_chosen_model", lambda _provider: "vendor/model")
    monkeypatch.setattr(
        handler_model_setup,
        "local_model_tests_path",
        lambda *_args, **_kwargs: tmp_path / "model_tests.json",
    )
    return handler


def test_model_test_records_duration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TD1: a model that answers after 300 ms records 300 ms, and keeps it."""
    result = _handler(tmp_path, monkeypatch, measured=True)._test("openrouter")
    assert result.status == "passed", result
    assert result.duration_ms is not None
    assert 200 <= result.duration_ms <= 400, result.duration_ms
    saved = json.loads((tmp_path / "model_tests.json").read_text())
    assert saved["openrouter"]["duration_ms"] == result.duration_ms


def test_unmeasured_run_records_no_duration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TD2: a receipt with no answer time gives none, not the run's wall time."""
    result = _handler(tmp_path, monkeypatch, measured=False)._test("openrouter")
    assert result.status == "passed", result
    assert result.duration_ms is None


def test_old_test_shows_no_duration() -> None:
    """TD2: a record without the field reads as unknown, and pages say nothing."""
    old = ModelModelTestResult.model_validate(
        {
            "provider": "openrouter",
            "status": "passed",
            "tested_at": "2026-12-01T09:12:00+00:00",
        }
    )
    assert old.duration_ms is None

    from omnimarket.nodes.node_onex_setup_effect.cli_history import answered_words

    assert answered_words(old.duration_ms) == ""
    assert answered_words(1200) == "answered in 1.2 s"
