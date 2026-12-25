# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The onex TUI says "Sign in", never "Login" (OMN-26620 AC42, AC49).

Failure modes:
  W1  a word the TUI shows reads "Login" (the signed-out first screen offered
      "Login" and "Exit"; AC49's control: 0.0.2 shows only Login and Exit).
  W2  the signed-out first screen does not offer "Sign in" and "Quit".
"""

from __future__ import annotations

import re
from collections.abc import Iterator

import pytest

from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design

pytestmark = pytest.mark.unit

_LOGIN = re.compile(r"\bLog ?in\b")


def _strings(value: object) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _strings(item)


def test_no_login_word_on_any_screen() -> None:
    """W1. Every string the TUI shows comes from tui_design.yaml; none says
    Login (the command `onex login` and `/login` stay lower case)."""
    shown = [s for s in _strings(tui_design().model_dump()) if _LOGIN.search(s)]
    assert shown == []


def test_first_screen_offers_sign_in_and_quit() -> None:
    """W2. AC49: the signed-out first screen offers Sign in and Quit. Amended
    2026-12-24 (AC216): the sign-in is the choice "With OmniNode"."""
    words = tui_design().words
    assert words["gate_sign_in"] == "With OmniNode"
    assert words["gate_sign_in_text"].startswith("Sign in ")
    assert words["gate_exit"] == "Quit"
