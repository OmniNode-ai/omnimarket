# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC26 (OMN-26620): what the pages know of the models comes from an existing reader.

Failure modes:
  U2  a machine with no store reports an order or a test that nothing measured.
  U4  the read makes the store.
  U5  the last test time or answer time of a model is not the saved one.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

pytestmark = [pytest.mark.unit, pytest.mark.timeout(90)]


def _read(db: Path, tests: Path | None = None):
    from omnimarket.nodes.node_onex_setup_effect.cli_usage import read_usage

    return read_usage(db, tests_path=tests or db.parent / "model_tests.json")


def test_no_store_measures_nothing(tmp_path: Path) -> None:
    """U2, U4."""
    usage = _read(tmp_path / "delegation.sqlite")
    assert usage.order == ()
    assert usage.tests == {}
    assert usage.tested_at == {}
    assert not (tmp_path / "delegation.sqlite").exists()


def test_saved_tests_give_the_time_and_the_answer_time(tmp_path: Path) -> None:
    """U5."""
    when = datetime(2026, 9, 28, 9, 12, tzinfo=UTC)
    saved = tmp_path / "model_tests.json"
    saved.write_text(
        json.dumps(
            {
                "openrouter": {
                    "provider": "openrouter",
                    "status": "passed",
                    "tested_at": when.isoformat(),
                    "model": "some/model",
                    "duration_ms": 1200,
                },
                "connection:x": [
                    {
                        "provider": "local",
                        "status": "passed",
                        "tested_at": when.isoformat(),
                        "model": "qwen",
                    }
                ],
            }
        )
    )
    usage = _read(tmp_path / "delegation.sqlite", saved)
    assert usage.tested_at["openrouter"] == when
    hosted = usage.tests["openrouter\tsome/model"]
    assert (hosted.tested_at, hosted.duration_ms) == (when, 1200)
    assert usage.tests["local\tqwen"].duration_ms is None
