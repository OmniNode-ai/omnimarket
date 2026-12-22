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
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingBaseRevisionStaleError,
    SettingReplyTimeoutError,
    SettingWriteConflictError,
)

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


_NOT_CHANGED = "The setting was not changed"
_READ_BACK = "onex settings get delegation_check_responders responders --with-revision"


@pytest.mark.parametrize(
    ("refusal", "setter_code", "shown", "hidden"),
    [
        pytest.param(
            SettingReplyTimeoutError,
            70,
            ("may hold the change", _READ_BACK, "before you set it again"),
            (_NOT_CHANGED,),
            id="reply-timeout",
        ),
        pytest.param(
            SettingBaseRevisionStaleError,
            65,
            ("Nothing was written", "Read it again", "set it again"),
            (_NOT_CHANGED,),
            id="stale-revision",
        ),
        pytest.param(
            SettingWriteConflictError,
            65,
            (_NOT_CHANGED,),
            ("may hold the change", "Read it again"),
            id="any-other-class",
        ),
    ],
)
@pytest.mark.parametrize("how", ["reports", "raises"])
def test_settings_set_prints_typed_refusal_with_its_sentence(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    how: str,
    refusal: type[Exception],
    setter_code: int,
    shown: tuple[str, ...],
    hidden: tuple[str, ...],
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    message = "first line of the refusal\nsecond line detail"

    def fake_set_main(_argv: list[str]) -> int:
        if how == "raises":
            raise refusal(message)
        # A line another library wrote first must not hide the refusal class.
        sys.stderr.write("some library warning\n")
        sys.stderr.write(
            f"node_overlay_setting_set_effect: {refusal.__name__}: {message}\n"
        )
        return setter_code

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
    assert result.exit_code == (1 if how == "raises" else setter_code), stderr
    assert f"{refusal.__name__}: first line of the refusal" in stderr
    assert "second line detail" not in stderr
    for text in shown:
        assert text in stderr
    for text in hidden:
        assert text not in stderr
