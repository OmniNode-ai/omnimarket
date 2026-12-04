# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One meaning per key, and the same hint ending, on the five tab pages
(OMN-26620 amendment 16, AC63 and the hint part of AC64).

The operator 2026-12-04, in chat: "hot keys use should be standard and
terminology also standard".

Failure modes:
  K1  one key means two things on two pages (x removes on Config, stops on Docker).
  K2  a hint line ends differently from the others, or says "? more".
  K3  a hint or label says "check" where the action is a test, or "use first".
  K4  Models still offers k (keys) or o (Auto), or r removes.
  K5  s on Docker only starts; stopping needs another key.
"""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from tests.unit.nodes.node_onex_setup_effect.dplus_support import selection

pytestmark = [pytest.mark.unit]

_PAGES = (
    "ProvidersScreen",
    "ModelPickScreen",
    "DelegationScreen",
    "DashboardScreen",
    "DockerScreen",
)

#: What each action means, so two names for one meaning are not a clash.
_MEANING = {
    "cancel": "back",
    "close": "back",
    "start": "start/stop",
    "stop": "start/stop",
    "start_or_stop": "start/stop",
    "flip": "on/off",
    "change_key": "change key",
    "remove": "remove",
    "test": "test",
    "open": "open",
    "save": "save",
    "details": "details",
}

_HINTS = (
    "hint_config",
    "hint_model",
    "hint_add_models",
    "hint_delegation_on",
    "hint_delegation_off",
    "hint_delegation_tasks_on",
    "hint_delegation_tasks_off",
    "hint_dashboard_running",
    "hint_dashboard_stopped",
    "hint_docker_stopped",
    "hint_docker_running",
)


def _keys(page: str) -> dict[str, str]:
    found: dict[str, str] = {}
    for binding in getattr(cli_tui, page).BINDINGS:
        for key in binding.key.split(","):
            found[key.strip()] = _MEANING.get(binding.action, binding.action)
    return found


def test_one_meaning_per_key() -> None:
    """K1: across the five pages, a key means one thing."""
    meanings: dict[str, set[str]] = {}
    for page in _PAGES:
        for key, meaning in _keys(page).items():
            meanings.setdefault(key, set()).add(meaning)
    clashes = {key: m for key, m in meanings.items() if len(m) > 1}
    assert clashes == {}, clashes


def test_hints_end_the_same() -> None:
    """K2, K3: every hint ends "esc back · ? keys" and uses the word list."""
    words = tui_design().words
    for name in _HINTS:
        hint = words[name]
        assert hint.endswith("esc back · ? keys"), (name, hint)
        for banned in ("? more", "check", "use first"):
            assert banned not in hint, (name, hint)
    # The Providers page (AC68) reads "Last test" from the Models word.
    assert words["model_last_test"] == "Last test"
    assert "check" not in words["config_test_again"]


def test_models_has_no_key_or_auto() -> None:
    """K4: no k, no o, and r does not remove on Models."""
    keys = _keys("ModelPickScreen")
    assert "k" not in keys
    assert "o" not in keys
    assert "r" not in keys


def test_docker_s_starts_and_stops() -> None:
    """K5: s stops a running stack and starts a stopped one; x does nothing."""
    keys = _keys("DockerScreen")
    assert keys["s"] == "start/stop"
    assert "x" not in keys
    page = cli_tui.DockerScreen(selection())
    done: list[str] = []
    page.action_start = lambda: done.append("start")  # type: ignore[method-assign]
    page.action_stop = lambda: done.append("stop")  # type: ignore[method-assign]
    page._up = True
    page.action_start_or_stop()
    page._up = False
    page.action_start_or_stop()
    assert done == ["stop", "start"]
