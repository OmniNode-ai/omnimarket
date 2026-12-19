# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Golden chain: node_collaborator_instruction_send_effect refuses to run a tick without its bus commands (OMN-27637)."""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_collaborator_instruction_send_effect.runtime_collaborator_instruction_send_tick import (
    main,
)

pytestmark = pytest.mark.unit


def test_a_tick_with_no_bus_commands_exits_2_and_sends_nothing(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code = main(["--now", "2026-12-17T04:00:00Z"], env={})
    assert code == 2
    assert "must all be set" in capsys.readouterr().err
