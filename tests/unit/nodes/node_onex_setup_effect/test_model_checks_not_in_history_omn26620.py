# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Model checks are not past tasks, nor today's runs (OMN-26620 AC56)."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest

from omnimarket.nodes.node_onex_setup_effect.cli_history import read_history
from omnimarket.nodes.node_onex_setup_effect.cli_usage import _today

pytestmark = pytest.mark.unit


def _store(path: Path, *, labelled: bool = True) -> Path:
    label = ", data_source text" if labelled else ""
    with sqlite3.connect(path) as db:
        db.execute(
            "create table delegation_events (created_at text, prompt_text text,"
            " response_text text, model_name text, terminal_failure_cause text,"
            f" modelled_savings_usd real, savings_measurement text{label})"
        )
        now = datetime.now(UTC).isoformat()
        rows = [
            ("my task", "real"),
            ("Reply with exactly one word: hello", "experiment"),
        ]
        for prompt, source in rows:
            values: list[object] = [now, prompt, "x", "m", None, None, None]
            if labelled:
                values.append(source)
            db.execute(
                f"insert into delegation_events values ({','.join('?' * len(values))})",
                values,
            )
    return path


def test_model_checks_are_not_past_tasks(tmp_path: Path) -> None:
    store = _store(tmp_path / "d.sqlite")
    assert [task.prompt for task in read_history(store)] == ["my task"]


def test_model_checks_are_not_todays_runs(tmp_path: Path) -> None:
    store = _store(tmp_path / "d.sqlite")
    # Amended 2026-12-06 (OMN-26620 Amendment 23, item 31): the day starts at a
    # local midnight, and the count has a third number, the failures.
    # Amended 2026-12-23 (OMN-26620 AC188): and a fourth, the never-sent ones.
    midnight = (
        datetime.now(UTC)
        .astimezone()
        .replace(hour=0, minute=0, second=0, microsecond=0)
    )
    assert _today(store, midnight) == (1, 0, 0, 0)


def test_an_older_store_without_the_label_is_still_read(tmp_path: Path) -> None:
    store = _store(tmp_path / "d.sqlite", labelled=False)
    assert len(read_history(store)) == 2
