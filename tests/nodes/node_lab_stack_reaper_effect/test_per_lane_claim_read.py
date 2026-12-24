# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The reaper reads and judges claims per stack lane, never the whole claim window."""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_lab_stack_reaper_effect.handlers.handler_lab_stack_reaper import (
    HandlerLabStackReaper,
)
from omnimarket.nodes.node_lab_stack_reaper_effect.handlers.lab_stack_claim_read import (
    lane_claim_rows,
    read_claim_rows,
)

from .test_lab_stack_reaper_effect import (
    NOW,
    PROJECT,
    TICKET_A,
    TICKET_B,
    A,
    B,
    Env,
    row,
)

pytestmark = pytest.mark.unit

OWN = [row("CLAIM"), row("TERMINAL", B, closes=A)]
#: The most rows the loader double answers inside its read bound.
READ_SLICE_ROWS = 2000


def _values(argv: Sequence[str], flag: str) -> list[str]:
    return [argv[i + 1] for i, arg in enumerate(argv) if arg == flag]


class BoundedLoader:
    """The rows loader at the process seam: a read of more than one slice times out."""

    def __init__(self, rows: Sequence[str]) -> None:
        self.rows = list(rows)
        self.reads: list[list[str]] = []
        self.answered: list[int] = []

    def run(self, argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        assert "omnimarket.nodes.node_ledger_rows_loader_effect" in argv, argv
        self.reads.append(argv)
        since = datetime.fromisoformat(_values(argv, "--since")[0])
        # The window length is honoured against the test's clock.
        cutoff = (NOW - (datetime.now(UTC) - since)).strftime("%Y-%m-%dT%H:%M:%SZ")
        kinds, lanes = _values(argv, "--kind"), _values(argv, "--lane")
        terms = _values(argv, "--term")
        found = [
            line
            for line in self.rows
            if line.split(" | ")[0] >= cutoff
            and line.split(" | ")[1] in kinds
            and (not lanes or any(f"| lane={lane} |" in line for lane in lanes))
            and (not terms or any(term in line for term in terms))
        ]
        if len(found) > READ_SLICE_ROWS:
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
        self.answered.append(len(found))
        return subprocess.CompletedProcess(
            argv, 0, "".join(f"{line}\n" for line in found), ""
        )


def test_a_pass_over_a_ledger_larger_than_one_slice_completes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = (NOW - timedelta(days=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    peers = [row("CLAIM", old, lane=f"peer{n}") for n in range(READ_SLICE_ROWS * 3)]
    env = Env(tmp_path / "env")
    loader = BoundedLoader([*peers, *OWN])
    monkeypatch.setattr(subprocess, "run", loader.run)

    result = HandlerLabStackReaper(env.run, append=env.append).handle(env.request())

    assert result.decision == "completed", result.line()
    assert PROJECT not in env.projects
    assert ["worker"] in [_values(read, "--lane") for read in loader.reads]
    assert max(loader.answered) <= len(OWN)


def test_a_lane_that_claimed_a_judged_ticket_is_read_with_its_terminal() -> None:
    claim = row("CLAIM", lane="other").replace(TICKET_A, TICKET_B)
    closing = row("TERMINAL", B, lane="other", closes=A)
    asked: list[tuple[tuple[str, ...], tuple[str, ...]]] = []

    def source(
        hours: int,
        kinds: Sequence[str],
        lanes: Sequence[str],
        terms: Sequence[str],
    ) -> list[str]:
        asked.append((tuple(lanes), tuple(terms)))
        return [claim, closing] if lanes else [claim]

    assert read_claim_rows(source, (), [TICKET_B]) == [claim, closing]
    assert asked[1:] == [((), (TICKET_B,)), (("other",), ())]


def test_only_the_judged_lanes_rows_are_folded() -> None:
    peers = [row("CLAIM", lane=f"peer{n}") for n in range(50)]
    assert lane_claim_rows([*peers, *OWN], ["WORKER"]) == OWN


def test_a_lane_that_claimed_a_judged_ticket_is_folded_too() -> None:
    other = row("CLAIM", lane="other").replace(TICKET_A, TICKET_B)
    assert lane_claim_rows([*OWN, other], (), [TICKET_B]) == [other]


def test_no_lane_and_no_ticket_folds_nothing() -> None:
    assert lane_claim_rows(OWN, ()) == []
