# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Settings refusals print only the first line of a typed store error (OMN-27741).

A multi-line ``OverlayNotInStoreError`` must not leak its second line into
the terminal, and the fixed refusal sentence must still be shown.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from click.testing import CliRunner

from omnimarket.handlers.overlay_store.store_in_memory import (
    InMemoryOverlayStore,
)
from omnimarket.handlers.settings import settings_cli
from omnimarket.handlers.settings.settings_cli import settings_group

pytestmark = pytest.mark.unit


def _stderr_text(result: object) -> str:
    """Click mixes stderr into the output unless told otherwise."""
    return str(getattr(result, "output", ""))


def test_settings_set_prints_typed_refusal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))

    def fake_set_main(*_args: object, **_kwargs: object) -> int:
        sys.stderr.write(
            "node_overlay_setting_set_effect: OverlayNotInStoreError: "
            "overlay delegation_check_responders has no first document\n"
            "second line detail\n"
        )
        return 65

    monkeypatch.setattr(settings_cli, "_set_main", fake_set_main)

    result = CliRunner().invoke(
        settings_group,
        [
            "set",
            "delegation_check_responders",
            "responders",
            '["new"]',
            "--actor",
            "lane-7",
        ],
        obj={"table": InMemoryOverlayStore()},
    )

    stderr = _stderr_text(result)
    assert result.exit_code == 65, result.output
    assert "OverlayNotInStoreError" in stderr
    assert "has no first document" in stderr
    assert "second line detail" not in stderr
    assert "The setting was not changed" in stderr


def test_settings_get_prints_typed_refusal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))

    class OverlayNotInStoreError(Exception):
        """Local stand-in for the store error raised by _current_with_revision."""

    def fake_current_with_revision(*_args: object, **_kwargs: object) -> object:
        raise OverlayNotInStoreError("no first document\nsecond line")

    monkeypatch.setattr(
        settings_cli, "_current_with_revision", fake_current_with_revision
    )

    result = CliRunner().invoke(
        settings_group,
        ["get", "delegation_check_responders", "responders"],
        obj={"table": InMemoryOverlayStore()},
    )

    stderr = _stderr_text(result)
    assert result.exit_code != 0, result.output
    assert "OverlayNotInStoreError" in stderr
    assert "no first document" in stderr
    assert "second line" not in stderr
    assert "could not read the settings store" in stderr
