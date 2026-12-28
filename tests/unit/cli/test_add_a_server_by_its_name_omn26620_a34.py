# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``onex models add ollama`` typed in a terminal (OMN-26620 AC193).

Failure modes, listed before the code:
  N1  the name is refused, or taken for a provider with a key.
  N2  the person is not asked for the model, or another one is stored.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from tests.unit.cli.test_find_local_servers_omn26620_a30 import (
    _add,
    _listing,
    _StandIn,
    _stored,
    ports,
    stand_in,
    terminal,
)
from tests.unit.cli.test_local_failed_skip_omn26620 import _Pinned, pinned, state

pytestmark = pytest.mark.unit

__all__ = ["pinned", "ports", "pytestmark", "stand_in", "state", "terminal"]


@pytest.mark.parametrize("model", ["m-1", "m-2"])
def test_ac193_the_server_on_this_computer_is_added_by_its_name(
    model: str,
    stand_in: Callable[..., _StandIn],
    ports: Callable[..., None],
    state: Path,
    pinned: _Pinned,
    terminal: None,
) -> None:
    """N1, N2."""
    ollama = stand_in(_listing("library", "m-1", "m-2"))
    ports(ollama=ollama.port)
    done = _add("ollama", typed=f"{model[-1]}\n")
    assert done.exit_code == 0, done.output
    assert _stored(state) == [(f"{ollama.url}/v1/chat/completions", model)]
