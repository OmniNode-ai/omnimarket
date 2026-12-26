# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What a real task says about the servers that got its text (OMN-26620 AC218).

The onex TUI reads from a finished task which servers were asked, and leaves out those that
never got the text. It knows them by what the command itself writes about them.

Failure modes:
  W1  a server that got the text, and whose answer was refused, is missing.
  W2  a server that was off is said to have got the text.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from omnimarket.nodes.node_onex_setup_effect.handlers.text_place import servers_asked
from tests.e2e.test_answer_in_parts_omn26620_a30 import (
    NO,
    SECOND,
    _Machine,
    _Model,
    model,
)

__all__ = ["model", "pytestmark"]

pytestmark = pytest.mark.e2e


def _asked(machine: _Machine) -> tuple[str, ...]:
    code, document, _ = machine.delegate()
    assert code == 0, document
    assert document["result"]["model_name"] == SECOND
    return servers_asked(document["result"]["attempts"])


def test_ac218_a_task_names_the_servers_that_got_its_text(
    tmp_path: Path, model: Callable[..., _Model]
) -> None:
    """W1, W2."""
    machine = _Machine(tmp_path)
    first, second = model(way="whole"), model(SECOND, way="whole")
    here = first.url.replace("127.0.0.1", "localhost")  # to tell the two apart
    added = machine.onex("models", "add", "local", "--url", here, "--model", first.name)
    assert added.returncode == 0, added.stderr[-2000:]
    machine.add(second)
    first.words = NO  # it passed its test, and refuses this task
    first.asked.clear()

    assert _asked(machine) == ("localhost", "127.0.0.1")
    assert first.asked, "the first server was not asked at all"

    first.close()
    first._server.server_close()
    assert _asked(machine) == ("127.0.0.1",)
