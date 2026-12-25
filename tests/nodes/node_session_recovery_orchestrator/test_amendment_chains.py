# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every in-force RULING stays in the block when ``amends=`` is a list or a chain (OMN-27484)."""

from datetime import UTC, datetime
from typing import cast

import pytest
from omnibase_core.container import ModelONEXContainer

from omnimarket.nodes.node_session_recovery_orchestrator.handlers.handler_session_recovery import (
    HandlerSessionRecovery,
)
from omnimarket.nodes.node_session_recovery_orchestrator.models import (
    ModelSessionRecoveryRequest,
    ModelSessionRecoveryResult,
)

_WINDOW_FROM = datetime(2026, 12, 18, 8, 0, 0, tzinfo=UTC)
_NOW = datetime(2026, 12, 19, 8, 0, 0, tzinfo=UTC)


class _NoReads:
    def captures(self, since: datetime) -> tuple[()]:
        return ()

    def promises(self, lane: str, now: datetime) -> tuple[()]:
        return ()


class _Container:
    def get_service(self, protocol: object) -> object:
        return _NoReads()


def _ruling(stamp: str, extra: str = "") -> str:
    return (
        f"{stamp} | RULING | lane=lane-r | principal=fixture-op-dev | "
        f"ticket=OMN-9000002 | question=Q | kind=decision | {extra}"
        f'"words of {stamp}"'
    )


def _render(rows: list[str], **budgets: int) -> ModelSessionRecoveryResult:
    handler = HandlerSessionRecovery(cast("ModelONEXContainer", _Container()))
    return handler.handle(
        ModelSessionRecoveryRequest(
            ledger_text="\n".join(rows),
            session_lane="lane-s",
            window_from=_WINDOW_FROM,
            now=_NOW,
            **budgets,
        )
    )


_A = "2026-12-18T12:00:00Z"
_B = "2026-12-18T12:10:00Z"
_C = "2026-12-18T12:20:00Z"
_D = "2026-12-18T12:30:00Z"
_OLD = "2026-12-01T09:00:00Z"

_CASES = {
    "chain": [
        _ruling(_A),
        _ruling(_B, f"amends={_A} | "),
        _ruling(_C, f"amends={_B} | "),
    ],
    "list": [_ruling(_A), _ruling(_B), _ruling(_C, f"amends={_A},{_B} | ")],
    "list_of_chain": [
        _ruling(_A),
        _ruling(_B, f"amends={_A} | "),
        _ruling(_C, f"amends={_A},{_B} | "),
        _ruling(_D, f"amends={_A},{_B},{_C} | "),
    ],
    "target_before_window": [_ruling(_OLD), _ruling(_B, f"amends={_OLD} | ")],
    "target_absent": [_ruling(_B, f"amends={_A} | ")],
    "target_superseded": [
        _ruling(_A),
        _ruling(_B, f"supersedes={_A} | "),
        _ruling(_C, f"amends={_A} | "),
    ],
}
_EXPECTED = {
    "chain": [_A, _B, _C],
    "list": [_A, _B, _C],
    "list_of_chain": [_A, _B, _C, _D],
    "target_before_window": [_B],
    "target_absent": [_B],
    "target_superseded": [_B, _C],
}


@pytest.mark.parametrize("degraded", [False, True])
@pytest.mark.parametrize("case", sorted(_CASES))
def test_every_in_force_ruling_is_listed_once(case: str, degraded: bool) -> None:
    budgets = {"render_ceiling_tokens": 1} if degraded else {}
    result = _render(_CASES[case], **budgets)

    assert result.degraded is degraded
    assert sorted(result.stamps) == sorted(_EXPECTED[case])
    for stamp in _EXPECTED[case]:
        assert stamp in result.block


@pytest.mark.parametrize("case", ["chain", "list_of_chain"])
def test_an_amendment_hangs_under_the_ruling_it_amends(case: str) -> None:
    result = _render(_CASES[case])

    item_lines = [ln for ln in result.block.splitlines() if ln.startswith("- 2026")]
    assert len(item_lines) == 1
    assert item_lines[0].startswith(f"- {_A} RULING")
