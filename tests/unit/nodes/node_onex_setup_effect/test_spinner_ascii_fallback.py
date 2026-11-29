# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC11 (OMN-26620): when the terminal cannot draw the spinner's glyphs, the
running task's spinner turns through the ASCII fallback frames in tui_design.yaml.

The design file is copied with fallback frames no code holds, so a frame list
written in Python cannot pass for the one the file names.

Failure modes:
  S1  a terminal that cannot encode the spinner glyphs is still sent them.
  S2  the fallback frames shown are not the ones tui_design.yaml names.
  S3  a terminal that can draw the glyphs is given the fallback.
"""

from __future__ import annotations

import io
import locale
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.models import model_tui_design
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
    ModelTuiDesign,
    load_tui_design,
)
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import _root
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui_activity import (
    _activity,
    _answer,
    _Answers,
    _running,
)
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui_cancel import _status

pytestmark = pytest.mark.unit

_DESIGN = Path(model_tui_design.__file__).resolve().parents[1] / "tui_design.yaml"
#: ASCII frames no code holds, planted in the copied design file.
_PLANTED = [".", "o", "O", "o"]


def _design(tmp_path: Path) -> ModelTuiDesign:
    loaded: dict[str, Any] = yaml.safe_load(_DESIGN.read_text(encoding="utf-8"))
    loaded["spinner"]["fallback_frames"] = _PLANTED
    loaded["spinner"]["ascii_frames"] = _PLANTED
    copy = tmp_path / "tui_design.yaml"
    copy.write_text(yaml.safe_dump(loaded, allow_unicode=True), encoding="utf-8")
    return load_tui_design(copy)


def _use(monkeypatch: pytest.MonkeyPatch, design: ModelTuiDesign) -> None:
    monkeypatch.setattr(model_tui_design, "tui_design", lambda: design)
    monkeypatch.setattr(cli_tui, "tui_design", lambda: design)


def _terminal(monkeypatch: pytest.MonkeyPatch, encoding: str) -> None:
    """A terminal whose output encoding is ``encoding``."""
    for name in ("stdout", "stderr"):
        stream = io.TextIOWrapper(io.BytesIO(), encoding=encoding)
        monkeypatch.setattr(sys, name, stream)
    monkeypatch.setattr(locale, "getpreferredencoding", lambda *_: encoding)


def test_spinner_ascii_fallback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """S1, S2: an ASCII terminal gets the file's fallback frames."""
    design = _design(tmp_path)
    _use(monkeypatch, design)
    _terminal(monkeypatch, "ascii")
    assert cli_tui._spinner_frames() == tuple(_PLANTED)


def test_a_terminal_that_draws_the_glyphs_keeps_them(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """S3, the control: a UTF-8 terminal gets the spinner frames."""
    design = _design(tmp_path)
    _use(monkeypatch, design)
    _terminal(monkeypatch, "utf-8")
    assert cli_tui._spinner_frames() == tuple(design.spinner.frames)


async def test_a_running_task_on_an_ascii_terminal_spins_the_fallback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """S1, S2 on screen: the live line of a running task."""
    design = _design(tmp_path)
    _use(monkeypatch, design)
    _terminal(monkeypatch, "ascii")
    runner = _Answers(_answer({}))
    app = cli_tui.OnexTui(root=_root, runner=runner, load_status=_status)
    async with app.run_test(size=(140, 40)) as pilot:
        await _running(pilot, app, runner)
        shown: set[str] = set()
        for _ in range(8):
            shown.add(str(_activity(app).render()).lstrip()[:1])
            await pilot.pause(0.1)
        runner.release.set()
    glyphs = set(design.spinner.frames) | set(design.activity.frames)
    assert shown, "no live line was drawn"
    assert shown <= set(_PLANTED), shown
    assert not shown & glyphs, shown
