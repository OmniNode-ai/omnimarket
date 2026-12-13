# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The start node's path flags take environment references (the orchestrator's declared host path defaults)."""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_remote_lane_start_orchestrator.runtime_remote_lane_start import (
    parser,
)

pytestmark = pytest.mark.unit

_REQUIRED = [
    "--overlay", "x", "--ledger", "y", "--pool-snapshot", "z", "--lane", "l",
    "--ticket", "OMN-1", "--model", "m", "--brief", "b", "--run-id", "r",
]  # fmt: skip


def _argv(**paths: str) -> list[str]:
    words = list(_REQUIRED)
    for flag, value in paths.items():
        words[words.index("--" + flag.replace("_", "-")) + 1] = value
    return words


def test_the_path_flags_expand_environment_references(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ONEX_TEST_STATE", "/state")
    args = parser().parse_args(
        _argv(
            ledger="$ONEX_TEST_STATE/ledger.md",
            pool_snapshot="${ONEX_TEST_STATE}/pool.json",
            brief="$ONEX_TEST_STATE/r.brief.md",
            overlay="$ONEX_TEST_STATE/o.yaml",
        )
    )
    assert (args.ledger, args.pool_snapshot, args.brief, args.overlay) == (
        "/state/ledger.md",
        "/state/pool.json",
        "/state/r.brief.md",
        "/state/o.yaml",
    )


def test_a_reference_the_host_does_not_set_stays_as_written(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ONEX_TEST_UNSET", raising=False)
    args = parser().parse_args(_argv(ledger="$ONEX_TEST_UNSET/ledger.md"))
    assert args.ledger == "$ONEX_TEST_UNSET/ledger.md"
