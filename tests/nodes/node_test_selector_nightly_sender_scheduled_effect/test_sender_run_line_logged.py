# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Each run event the handler returns must also be logged at INFO by the handler module logger."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from tests.nodes.node_test_selector_nightly_sender_scheduled_effect.support import (
    AFTER_NIGHTLY,
    NODE,
    FakeRuns,
    FakeSender,
    handler,
    run_view,
    tick,
)

pytestmark = pytest.mark.unit

HANDLER_LOGGER = (
    "omnimarket.nodes.node_test_selector_nightly_sender_scheduled_effect"
    ".handlers.handler_nightly_sender_scheduled"
)


def test_sender_run_line_logged_not_terminal_night_logs_one_line(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=HANDLER_LOGGER)
    sender = FakeSender()
    h = handler(tmp_path, FakeRuns((run_view(status="in_progress"),)), sender)
    event = h.handle(tick(AFTER_NIGHTLY))
    assert event is not None
    assert event.outcome == "completed"
    assert "waiting" in event.detail

    run_lines = [
        r
        for r in caplog.records
        if r.name == HANDLER_LOGGER and r.levelno == logging.INFO
    ]
    assert len(run_lines) == 1
    line = run_lines[0].getMessage()
    assert NODE in line
    assert "completed" in line
    assert "waiting" in line


def test_sender_run_line_logged_terminal_night_logs_one_line(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=HANDLER_LOGGER)
    sender = FakeSender()
    h = handler(tmp_path, FakeRuns((run_view(),)), sender)
    event = h.handle(tick(AFTER_NIGHTLY))
    assert event is not None
    assert event.outcome == "completed"
    assert "sent collect_nightly=collected" in event.detail

    run_lines = [
        r
        for r in caplog.records
        if r.name == HANDLER_LOGGER and r.levelno == logging.INFO
    ]
    assert len(run_lines) == 1
    line = run_lines[0].getMessage()
    assert "completed" in line
    assert "sent collect_nightly=collected" in line
