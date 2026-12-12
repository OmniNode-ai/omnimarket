# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The session recovery orchestrator renders one bounded block of in-force items (OMN-27484, plan task RC.6)."""

from __future__ import annotations

import re
from datetime import UTC, datetime

from omnimarket.nodes.node_session_recovery_orchestrator import (
    NodeSessionRecoveryOrchestrator,
)
from omnimarket.nodes.node_session_recovery_orchestrator.models.model_session_recovery import (
    ModelCaptureRecord,
    ModelSessionRecoveryRequest,
)

NOW = datetime(2026, 12, 12, 18, 0, 0, tzinfo=UTC)
P = "principal=fixture-principal"
LANE = "orchestrator-31d9-swarm"
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def pid(n: int) -> str:
    return f"00000000-0000-4000-8000-{n:012d}"


def hold(stamp: str, name: str, until: str | None = None) -> str:
    cell = f" | until={until}" if until else ""
    return (
        f"{stamp} | HOLD | lane={name} | {P} | id={stamp}-{name} | to=all | "
        f"ticket=OMN-1{cell} | stop the thing {name}"
    )


def ruling(stamp: str, extra: str = "", text: str = "the words") -> str:
    return (
        f"{stamp} | RULING | lane={LANE} | {P} | ticket=OMN-21090 | question=q{stamp}? | "
        f'kind=decision{extra} | "{text}" | meaning of {stamp}'
    )


def msg(stamp: str, sender: str, to: str, extra: str = "", text: str = "body") -> str:
    return (
        f"{stamp} | MSG | from={sender} | {P} | id={stamp}-{sender} | to={to} | "
        f"ticket=OMN-1{extra} | {text}"
    )


LEDGER = "\n".join(
    [
        hold("2026-12-01T10:00:00Z", "oldhold"),
        hold("2026-12-12T08:00:00Z", "releasedhold"),
        f"2026-12-12T09:00:00Z | RELEASE | lane=x | {P} | re=2026-12-12T08:00:00Z-releasedhold | freed",
        hold("2026-12-12T07:00:00Z", "expiredhold", until="2026-12-12T09:00:00Z"),
        ruling("2026-12-12T10:00:00Z", text="ruling kept"),
        ruling(
            "2026-12-12T11:00:00Z", " | amends=2026-12-12T10:00:00Z", "the amendment"
        ),
        ruling("2026-12-12T07:30:00Z", text="superseded ruling"),
        ruling(
            "2026-12-12T12:00:00Z", " | supersedes=2026-12-12T07:30:00Z", "replacement"
        ),
        ruling("2026-12-12T13:00:00Z", f" | prompt_id={pid(1)}", "ruled prompt"),
        f"2026-12-12T12:30:00Z | OPERATOR-CONSENT | lane={LANE} | {P} | ticket=OMN-1 | "
        'verbatim=encoded | "%22go%22" | APPROVED SCOPE: a | OUT OF SCOPE: b',
        msg(
            "2026-12-12T13:00:00Z", "q1", "operator", ' | question="open question one?"'
        ),
        msg(
            "2026-12-12T13:10:00Z", "q2", "operator", ' | question="answered question?"'
        ),
        f"2026-12-12T13:20:00Z | ACK | from={LANE} | {P} | id=2026-12-12T13:20:00Z-{LANE} | "
        "to=q2 | re=2026-12-12T13:10:00Z-q2 | read",
        msg(
            "2026-12-12T14:00:00Z",
            LANE,
            LANE,
            " | due=2026-12-12T15:00:00Z",
            "promise overdue",
        ),
        msg(
            "2026-12-12T14:05:00Z",
            LANE,
            LANE,
            " | due=2026-12-13T09:00:00Z",
            "promise pending",
        ),
        msg(
            "2026-12-12T14:10:00Z",
            LANE,
            LANE,
            " | after=OmniNode-ai/omnimarket#1",
            "promise conditional",
        ),
        msg(
            "2026-12-12T14:15:00Z",
            LANE,
            LANE,
            " | due=2026-12-12T15:30:00Z",
            "promise kept",
        ),
        f"2026-12-12T16:00:00Z | ACK | from={LANE} | {P} | id=2026-12-12T16:00:00Z-{LANE} | "
        f"to={LANE} | re=2026-12-12T14:15:00Z-{LANE} | kept",
        f"2026-12-12T09:30:00Z | CLAIM | lane=livelane | actor=a | model=m | ticket=OMN-9 | {P} | scope=s | est ~1 lane-hours; displaces x; (OMN-9)",
    ]
)

CAPTURES = (
    ModelCaptureRecord(
        prompt_id=pid(1),
        said_at="2026-12-12T12:50:00Z",
        text="ruled words",
        kind="decision",
    ),
    ModelCaptureRecord(
        prompt_id=pid(2),
        said_at="2026-12-12T13:50:00Z",
        text="never lose the rule X",
        kind="decision",
    ),
    ModelCaptureRecord(
        prompt_id=pid(3),
        said_at="2026-12-12T14:50:00Z",
        text="always do Y first " + "z" * 400,
        kind="chat",
    ),
    ModelCaptureRecord(
        prompt_id=pid(4),
        said_at="2026-12-12T15:50:00Z",
        text="unclassified rule",
        kind=None,
    ),
)


def request(**over: object) -> ModelSessionRecoveryRequest:
    base: dict[str, object] = {
        "ledger_text": LEDGER,
        "captures": CAPTURES,
        "session_lane": LANE,
        "now": NOW,
    }
    base.update(over)
    return ModelSessionRecoveryRequest(**base)  # type: ignore[arg-type]


def run(req: ModelSessionRecoveryRequest) -> str:
    return NodeSessionRecoveryOrchestrator().handle(req).block_text


def test_block_contains_every_item() -> None:
    block = run(request())
    for stamp in (
        "2026-12-01T10:00:00Z",  # hold older than the window, unreleased
        "2026-12-12T10:00:00Z",  # ruling
        "2026-12-12T11:00:00Z",  # its amendment, beside it
        "2026-12-12T12:00:00Z",  # the replacement ruling
        "2026-12-12T12:30:00Z",  # consent
        "2026-12-12T13:00:00Z",  # open question
        "2026-12-12T14:00:00Z",  # overdue promise
        "2026-12-12T14:05:00Z",  # pending promise
        "2026-12-12T14:10:00Z",  # conditional promise
    ):
        assert stamp in block, stamp
    assert re.search(r"2026-12-12T14:00:00Z.*overdue", block)
    assert re.search(r"2026-12-12T14:05:00Z.*pending", block)
    assert re.search(
        r"2026-12-12T14:10:00Z.*conditional.*after=OmniNode-ai/omnimarket#1", block
    )
    assert "the amendment" in block


def test_closed_items_absent() -> None:
    block = run(request())
    for gone in (
        "2026-12-12T08:00:00Z",  # released hold
        "2026-12-12T07:00:00Z",  # expired hold
        "2026-12-12T07:30:00Z",  # superseded ruling
        "2026-12-12T13:10:00Z",  # answered question
        "2026-12-12T14:15:00Z",  # kept promise
    ):
        assert gone not in block, gone


def test_unruled_captures_listed_ruled_one_not() -> None:
    block = run(request())
    for n in (2, 3, 4):
        assert pid(n) in block
    assert "never lose the rule X" in block
    assert "unclassified rule" in block  # no classification at all
    assert "ruled words" not in block  # a RULING cites prompt_id=pid(1)
    assert "no ruling" in block


def test_misclassified_chat_rule_present() -> None:
    block = run(request())
    line = next(x for x in block.splitlines() if pid(3) in x)
    assert "always do Y first" in line
    assert len(line) < 600  # a chat capture is one index line


def test_rule_in_last_sentence_survives() -> None:
    text = "filler. " * 1200 + "THE RULE: never ship on friday."
    assert len(text) > 9000
    caps = (
        ModelCaptureRecord(
            prompt_id=pid(9), said_at="2026-12-12T15:00:00Z", text=text, kind="decision"
        ),
    )
    block = run(request(captures=caps))
    assert "THE RULE: never ship on friday." in block
    assert "cut" in block  # marked as cut, with the reader command


def test_mandatory_kinds_survive_budget() -> None:
    claims = "\n".join(
        f"2026-12-12T09:{m:02d}:00Z | CLAIM | lane=lane{m} | actor=a | model=m | ticket=OMN-9 | {P} | scope=s | est ~1 lane-hours; displaces x; (OMN-9)"
        for m in range(40)
    )
    result = NodeSessionRecoveryOrchestrator().handle(
        request(ledger_text=LEDGER + "\n" + claims, budget_tokens=400, live_lanes=())
    )
    block = result.block_text
    for stamp in ("2026-12-01T10:00:00Z", "2026-12-12T14:00:00Z"):
        assert stamp in block
    assert pid(2) in block
    assert "lane7" not in block  # discretionary claims were cut
    assert result.dropped_by_kind.get("dead_lane", 0) >= 40
    assert re.search(r"dead_lane\D+\d+", block)  # cut to a count, with a command


def test_hard_limit_bounds_block_and_counts_drops() -> None:
    caps = tuple(
        ModelCaptureRecord(
            prompt_id=pid(1000 + n),
            said_at=f"2026-12-12T{6 + n // 200:02d}:{(n % 200) // 4:02d}:{(n % 4) * 15:02d}Z",
            text=f"rule number {n} " + "w" * 2000,
            kind="decision",
        )
        for n in range(2000)
    )
    result = NodeSessionRecoveryOrchestrator().handle(request(captures=caps))
    assert len(result.block_text) <= 20_000 * 4 + 400
    assert result.dropped_by_kind["unruled_capture"] > 0
    kept = [n for n in range(2000) if pid(1000 + n) in result.block_text]
    assert len(kept) + result.dropped_by_kind["unruled_capture"] >= 2000
    assert "unruled_capture" in result.block_text.splitlines()[
        -2
    ] + result.block_text.splitlines()[-1] or any(
        "unruled_capture" in x and str(result.dropped_by_kind["unruled_capture"]) in x
        for x in result.block_text.splitlines()
    )


def test_no_ledger_write_in_sync_phase() -> None:
    result = NodeSessionRecoveryOrchestrator().handle(request())
    assert result.rows_to_append == ()


def test_trailer_accepted_by_reviewed() -> None:
    result = NodeSessionRecoveryOrchestrator().handle(request())
    last = result.block_text.rstrip().splitlines()[-1]
    assert last == result.trailer
    match = re.search(r"reviewed=(\S+)", result.trailer)
    assert match is not None
    bounds = match.group(1).split("..")
    assert len(bounds) == 2
    assert all(UUID_RE.match(b) for b in bounds)
    order = [c.prompt_id for c in CAPTURES]
    assert bounds == [order[0], order[-1]]
    assert order.index(bounds[0]) <= order.index(bounds[1])
    # a prompt id outside the captured range is rejected by the same check
    from omnimarket.nodes.node_session_recovery_orchestrator.handlers.handler_session_recovery import (
        reviewed_range_refusal,
    )

    assert reviewed_range_refusal(match.group(1), order) is None
    assert reviewed_range_refusal(f"{pid(77)}..{order[-1]}", order) is not None
    assert reviewed_range_refusal(f"{order[-1]}..{order[0]}", order) is not None


def test_index_one_entry_per_row_and_rollup_about_sixty_lines() -> None:
    result = NodeSessionRecoveryOrchestrator().handle(request(mode="index"))
    rows = [x for x in LEDGER.splitlines() if x.strip()]
    assert len(result.index_entries) == len(rows)
    assert all(len(e) <= 200 for e in result.index_entries)
    lines = result.block_text.splitlines()
    assert len(lines) <= 60
    assert sum("lookup" in x for x in lines) == 1  # one lookup command
