# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The backfill declares a proves line from the criteria it quotes (OMN-27845).

Exemplar: tests/test_queue_backfill_door_omn27478.py. Every input is inline; no test
reads a ledger. The intake check reused is ``row_verdict`` of the lab fill's queue intake.
"""

from __future__ import annotations

from typing import Any

import pytest

from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.queue_intake import (
    row_verdict,
)
from omnimarket.nodes.node_queue_backfill_compute.handlers.handler_queue_backfill import (
    HandlerQueueBackfill,
    proves_line,
)
from omnimarket.nodes.node_queue_backfill_compute.models.model_queue_backfill import (
    ModelQueueBackfillRequest,
)

pytestmark = pytest.mark.unit

READ_AT = "2026-12-18T05:55:00Z"
SITE = "pkg@dev:src/pkg/mod.py"
THREE = [
    "AC1: first -- falsifier: pytest -k a",
    "AC2: second -- falsifier: pytest -k b",
    "AC3: integrated: after deploy -- falsifier: read back",
]


def run(tid: str, criteria: list[str]) -> Any:
    row = {
        "row_id": "R1",
        "label": "STALLED",
        "ticket": {
            "id": tid,
            "title": f"title {tid}",
            "repo": "pkg",
            "fix_site": SITE,
            "criteria": criteria,
        },
        "next_step": "re-queue",
    }
    return HandlerQueueBackfill().handle(
        ModelQueueBackfillRequest(tracker_rows=[row], read_at=READ_AT)
    )


def test_proves_names_non_integrated_labels() -> None:
    assert proves_line(THREE) == "proves: AC1, AC2"
    brief = run("OMN-5001", THREE).lines[0].brief
    last_quote = max(i for i, b in enumerate(brief) if b.startswith("> "))
    assert brief[last_quote + 1] == "proves: AC1, AC2"
    assert sum(b.startswith("proves:") for b in brief) == 1


def test_no_nameable_label_is_skipped() -> None:
    assert proves_line(["AC1: integrated: x", "AC2: integrated y"]) == ""
    assert proves_line(["no label here"]) == ""
    for criteria in (["AC1: integrated: x"], ["unlabelled text"], []):
        result = run("OMN-5002", criteria)
        assert result.lines == []
        assert [(s.ticket, s.reason) for s in result.skipped] == [
            ("OMN-5002", "needs-proves")
        ]


def _verdict(brief: list[str]) -> tuple[str, ...]:
    quotes = [b[2:] for b in brief if b.startswith("> ")]
    return row_verdict(
        "OMN-1",
        "pkg",
        "-",
        "\n".join(brief),
        live_criteria=frozenset(" ".join(q.split()) for q in quotes),
        base_tree=lambda _repo, _base: frozenset({"src/pkg/mod.py"}),
        public_repos=frozenset(),
        parked={},
        now=READ_AT,
        environ={"ONEX_UMBRELLA_TICKETS": "OMN-19998"},
    )


def _bare(criteria: list[str]) -> list[str]:
    return [
        f"Read at: {READ_AT}",
        "recorded line",
        f"fix-site: {SITE}",
        "ticket-criteria: OMN-1",
        *(f"> {c}" for c in criteria),
    ]


def _labelled(n: int) -> list[str]:
    out = [f"AC{i}: criterion {i} -- falsifier: pytest -k c{i}" for i in range(1, n)]
    out.append(f"AC{n}: integrated: read after deploy -- falsifier: read back")
    return out


def test_recorded_refused_six_pass_row_verdict() -> None:
    five_whys = [_labelled(3), _labelled(4), _labelled(4)]
    fill_built = [_labelled(2), _labelled(2), _labelled(2)]
    assert len(five_whys + fill_built) == 6
    for criteria in five_whys + fill_built:
        brief = _bare(criteria)
        refused = _verdict(brief)
        assert [r for r in refused if r.startswith("CRITERIA-FIT")], refused
        last = max(i for i, b in enumerate(brief) if b.startswith("> "))
        fixed = [*brief[: last + 1], proves_line(criteria), *brief[last + 1 :]]
        assert _verdict(fixed) == ()
