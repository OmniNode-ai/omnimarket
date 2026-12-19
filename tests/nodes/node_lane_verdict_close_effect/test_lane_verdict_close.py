# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27913: a lane's superseded verdict closes its pull request under the controller's close rule."""

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from omnimarket.nodes.node_lane_verdict_close_effect.handlers.handler_lane_verdict_close import (
    HandlerLaneVerdictClose,
)
from omnimarket.nodes.node_lane_verdict_close_effect.models import (
    ModelLaneVerdictCloseCommand,
    ModelLivePr,
    ProtocolLaneVerdictCloseSettings,
    ProtocolPrScm,
)
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    InMemoryLedger,
)
from omnimarket.nodes.node_reading_writer_effect.protocols import (
    ProtocolLedgerRowSource,
    ProtocolReadingAppender,
)

_INTERNAL = "omnibase" + "_internal"
FIXED_STAMP = datetime(2026, 12, 18, 22, 0, 0, tzinfo=UTC)
SINCE_STAMP = datetime(2026, 12, 18, 21, 0, 0, tzinfo=UTC)


def _clock():
    return FIXED_STAMP


def _since_clock():
    return SINCE_STAMP


class FakeScm:
    def __init__(self):
        self.calls: list[tuple] = []
        self.prs: dict[str, ModelLivePr] = {}
        self.states: dict[str, str] = {}

    def read_pr(self, ref: str) -> ModelLivePr | None:
        return self.prs.get(ref)

    def read_state(self, ref: str) -> str | None:
        return self.states.get(ref)

    def claim(self, ref: str) -> bool:
        self.calls.append(("claim", ref))
        return True

    def comment(self, ref: str, body: str) -> bool:
        self.calls.append(("comment", ref, body))
        return True

    def close(self, ref: str) -> bool:
        self.calls.append(("close", ref))
        return True


class _Container:
    """The container the handler resolves its ports from, keyed by protocol."""

    def __init__(
        self, ledger: InMemoryLedger, appender: InMemoryLedger, scm: FakeScm, lane: str
    ) -> None:
        settings = SimpleNamespace(lane=lane, now=_clock)
        self._services: dict[Any, Any] = {
            ProtocolLedgerRowSource: ledger,
            ProtocolReadingAppender: appender,
            ProtocolPrScm: scm,
            ProtocolLaneVerdictCloseSettings: settings,
        }

    def get_service(self, protocol_type: Any, service_name: str | None = None) -> Any:
        return self._services[protocol_type]


def _make_handler(
    ledger: InMemoryLedger,
    appender: InMemoryLedger,
    scm: FakeScm,
    lane: str = "q-a",
) -> HandlerLaneVerdictClose:
    return HandlerLaneVerdictClose(_Container(ledger, appender, scm, lane))


def _make_command(
    since: datetime = SINCE_STAMP, write: bool = True
) -> ModelLaneVerdictCloseCommand:
    return ModelLaneVerdictCloseCommand(
        correlation_id="corr-001",
        since=since,
        write=write,
    )


def _ledger_with_terminal(
    lane: str,
    ticket: str,
    pr_ref: str,
    superseded_by: str,
    head: str,
    stamp: str = "2026-12-18T22:00:00Z",
) -> InMemoryLedger:
    claim_line = f"{stamp} | CLAIM | lane={lane} | ticket={ticket} | pr={pr_ref} | text"
    terminal_line = (
        f"{stamp} | TERMINAL | lane={lane} | ticket={ticket} | "
        f"outcome=superseded | superseded-by={superseded_by} | head={head} | text"
    )
    return InMemoryLedger([claim_line, terminal_line])


# ── Group 1: Core close / refuse logic ──────────────────────────────────────


def test_close_superseder_merged():
    """OPEN PR, same head, superseder MERGED -> closed with claim, comment, close in order."""
    ref = "OmniNode-ai/omnibase_infra#6793"
    superseder_ref = "OmniNode-ai/omnibase_infra#6767"
    head = "a" * 40

    ledger = _ledger_with_terminal(
        "q-a", "OMN-1", "omnibase_infra#6793", "omnibase_infra#6767", head
    )
    appender = ledger
    scm = FakeScm()

    scm.prs[ref] = ModelLivePr(
        state="OPEN", head=head, title="feat: some change", author_is_bot=False
    )
    scm.states[ref] = "OPEN"
    scm.states[superseder_ref] = "MERGED"

    handler = _make_handler(ledger, appender, scm)
    result = handler.handle(_make_command())

    assert result.closed == (ref,)
    assert result.refused == ()
    assert result.already_closed == ()
    assert result.skipped == ()

    call_ops = [c[0] for c in scm.calls]
    assert call_ops == ["claim", "comment", "close"]
    assert scm.calls[1][1] == ref
    assert "close" in scm.calls[1][2].lower()
    assert "6767" in scm.calls[1][2]


def test_close_empty_net_diff():
    """OPEN PR, same head, empty net diff (additions=0, deletions=0, changed_files=0) -> closed."""
    ref = "OmniNode-ai/omnibase_infra#100"
    head = "b" * 40

    ledger = _ledger_with_terminal(
        "q-a", "OMN-2", "omnibase_infra#100", "omnibase_infra#101", head
    )
    appender = ledger
    scm = FakeScm()

    scm.prs[ref] = ModelLivePr(
        state="OPEN",
        head=head,
        title="feat: empty diff",
        additions=0,
        deletions=0,
        changed_files=0,
    )
    scm.states[ref] = "OPEN"
    scm.states["OmniNode-ai/omnibase_infra#101"] = "OPEN"

    handler = _make_handler(ledger, appender, scm)
    result = handler.handle(_make_command())

    assert result.closed == (ref,)
    call_ops = [c[0] for c in scm.calls]
    assert call_ops == ["claim", "comment", "close"]


def test_close_refuses_when_head_moved():
    """PR head differs from TERMINAL head -> refused, no scm write calls."""
    ref = "OmniNode-ai/omnibase_infra#200"
    terminal_head = "c" * 40
    live_head = "d" * 40

    ledger = _ledger_with_terminal(
        "q-a", "OMN-3", "omnibase_infra#200", "omnibase_infra#201", terminal_head
    )
    appender = ledger
    scm = FakeScm()

    scm.prs[ref] = ModelLivePr(state="OPEN", head=live_head, title="feat: moved")
    scm.states[ref] = "OPEN"
    scm.states["OmniNode-ai/omnibase_infra#201"] = "MERGED"

    handler = _make_handler(ledger, appender, scm)
    result = handler.handle(_make_command())

    assert result.refused != ()
    assert result.closed == ()
    write_calls = [c for c in scm.calls if c[0] in ("claim", "comment", "close")]
    assert write_calls == []


def test_close_refuses_when_superseder_open():
    """Superseder is OPEN (not MERGED), non-empty diff -> refused, no scm write calls."""
    ref = "OmniNode-ai/omnibase_infra#300"
    superseder_ref = "OmniNode-ai/omnibase_infra#301"
    head = "e" * 40

    ledger = _ledger_with_terminal(
        "q-a", "OMN-4", "omnibase_infra#300", "omnibase_infra#301", head
    )
    appender = ledger
    scm = FakeScm()

    scm.prs[ref] = ModelLivePr(
        state="OPEN",
        head=head,
        title="feat: real changes",
        additions=10,
        deletions=5,
        changed_files=3,
    )
    scm.states[ref] = "OPEN"
    scm.states[superseder_ref] = "OPEN"

    handler = _make_handler(ledger, appender, scm)
    result = handler.handle(_make_command())

    assert result.refused != ()
    assert result.closed == ()
    write_calls = [c for c in scm.calls if c[0] in ("claim", "comment", "close")]
    assert write_calls == []


def test_close_refuses_when_claim_not_held():
    """claim() returns False -> no comment, no close, one refusal row appended."""
    ref = "OmniNode-ai/omnibase_infra#400"
    superseder_ref = "OmniNode-ai/omnibase_infra#401"
    head = "f" * 40

    ledger = _ledger_with_terminal(
        "q-a", "OMN-5", "omnibase_infra#400", "omnibase_infra#401", head
    )
    appender = ledger
    scm = FakeScm()

    scm.prs[ref] = ModelLivePr(state="OPEN", head=head, title="feat: claim test")
    scm.states[ref] = "OPEN"
    scm.states[superseder_ref] = "MERGED"

    # Override claim to return False
    def failing_claim(r):
        scm.calls.append(("claim", r))
        return False

    scm.claim = failing_claim

    handler = _make_handler(ledger, appender, scm)
    result = handler.handle(_make_command())

    assert result.refused != ()
    assert result.closed == ()
    ops = [c[0] for c in scm.calls]
    assert "comment" not in ops
    assert "close" not in ops
    # One refusal STATUS row appended
    assert len(appender.lines) >= 1
    refusal_line = appender.lines[-1]
    assert "verdict=refused" in refusal_line
    assert "action=lane-verdict-close" in refusal_line


def test_close_refuses_release_train_pr():
    """Release-train PR (bot author, release title) with empty diff -> refused."""
    ref = "OmniNode-ai/omnibase_core#500"
    head = "0" * 40

    ledger = _ledger_with_terminal(
        "q-a", "OMN-6", "omnibase_core#500", "omnibase_core#501", head
    )
    appender = ledger
    scm = FakeScm()

    scm.prs[ref] = ModelLivePr(
        state="OPEN",
        head=head,
        title="chore: release omnibase_core 1.2.3 (OMN-99999)",
        author_is_bot=True,
        additions=0,
        deletions=0,
        changed_files=0,
    )
    scm.states[ref] = "OPEN"
    scm.states["OmniNode-ai/omnibase_core#501"] = "OPEN"

    handler = _make_handler(ledger, appender, scm)
    result = handler.handle(_make_command())

    assert result.refused != ()
    assert result.closed == ()
    write_calls = [c for c in scm.calls if c[0] in ("claim", "comment", "close")]
    assert write_calls == []


def test_close_verdict_already_closed():
    """PR is already in a closed/merged state -> already_closed."""
    ref = "OmniNode-ai/omnibase_infra#600"
    head = "1" * 40

    ledger = _ledger_with_terminal(
        "q-a", "OMN-7", "omnibase_infra#600", "omnibase_infra#601", head
    )
    appender = ledger
    scm = FakeScm()

    scm.prs[ref] = ModelLivePr(state="CLOSED", head=head, title="feat: already closed")
    scm.states[ref] = "CLOSED"
    scm.states["OmniNode-ai/omnibase_infra#601"] = "MERGED"

    handler = _make_handler(ledger, appender, scm)
    result = handler.handle(_make_command())

    assert result.already_closed == (ref,)
    assert result.closed == ()
    assert result.refused == ()
    write_calls = [c for c in scm.calls if c[0] in ("claim", "comment", "close")]
    assert write_calls == []


# ── Group 2: Once-per-head idempotency ──────────────────────────────────────


def test_once_per_head_second_pass_writes_nothing():
    """Two handlers over the same ledger lines + appender; second makes no scm calls, no new rows."""
    ref = "OmniNode-ai/omnibase_infra#700"
    superseder_ref = "OmniNode-ai/omnibase_infra#701"
    head = "2" * 40

    ledger = _ledger_with_terminal(
        "q-a", "OMN-8", "omnibase_infra#700", "omnibase_infra#701", head
    )
    appender = ledger
    scm = FakeScm()

    scm.prs[ref] = ModelLivePr(state="OPEN", head=head, title="feat: idempotent")
    scm.states[ref] = "OPEN"
    scm.states[superseder_ref] = "MERGED"

    handler1 = _make_handler(ledger, appender, scm)
    result1 = handler1.handle(_make_command())
    assert result1.closed == (ref,)
    rows_after_first = len(appender.lines)
    calls_after_first = len(scm.calls)

    # Second pass: new handler, same ledger and appender
    handler2 = _make_handler(ledger, appender, scm)
    result2 = handler2.handle(_make_command())

    assert result2.closed == ()
    assert result2.refused == ()
    assert len(appender.lines) == rows_after_first
    assert len(scm.calls) == calls_after_first


def test_once_per_head_refusal_writes_one_status_row_with_reason():
    """A refusal appends exactly one STATUS row containing the reason."""
    ref = "OmniNode-ai/omnibase_infra#800"
    head = "3" * 40

    ledger = _ledger_with_terminal(
        "q-a", "OMN-9", "omnibase_infra#800", "omnibase_infra#801", head
    )
    appender = ledger
    scm = FakeScm()

    # Head moved -> refusal
    scm.prs[ref] = ModelLivePr(state="OPEN", head="9" * 40, title="feat: head moved")
    scm.states[ref] = "OPEN"
    scm.states["OmniNode-ai/omnibase_infra#801"] = "MERGED"

    handler = _make_handler(ledger, appender, scm)
    result = handler.handle(_make_command())

    assert result.refused != ()
    status_rows = [row for row in appender.lines if "action=lane-verdict-close" in row]
    assert len(status_rows) == 1
    assert "verdict=refused" in status_rows[0]
    assert "reason=" in status_rows[0]


def test_once_per_head_new_head_is_judged_anew():
    """A TERMINAL for the same PR with a different head is judged anew (not deduplicated)."""
    ref = "OmniNode-ai/omnibase_infra#900"
    superseder_ref = "OmniNode-ai/omnibase_infra#901"
    head_v1 = "4" * 40
    head_v2 = "5" * 40

    ledger = InMemoryLedger(
        [
            "2026-12-18T22:00:00Z | CLAIM | lane=q-a | ticket=OMN-10 | pr=omnibase_infra#900 | text",
            "2026-12-18T22:30:00Z | TERMINAL | lane=q-a | ticket=OMN-10 | outcome=superseded"
            f" | superseded-by=omnibase_infra#901 | head={head_v1} | text",
            "2026-12-18T23:00:00Z | TERMINAL | lane=q-a | ticket=OMN-10 | outcome=superseded"
            f" | superseded-by=omnibase_infra#901 | head={head_v2} | text",
        ]
    )
    appender = ledger
    scm = FakeScm()

    scm.prs[ref] = ModelLivePr(state="OPEN", head=head_v2, title="feat: new head")
    scm.states[ref] = "OPEN"
    scm.states[superseder_ref] = "MERGED"

    handler = _make_handler(ledger, appender, scm)
    result = handler.handle(_make_command())

    # The second TERMINAL (head_v2) matches the live head, so it should close
    assert result.closed == (ref,)
    call_ops = [c[0] for c in scm.calls]
    assert call_ops == ["claim", "comment", "close"]


# ── Group 3: Recorded 2026-12-18 cases ──────────────────────────────────────


@pytest.mark.parametrize(
    (
        "pr_repo",
        "pr_num",
        "superseder_repo",
        "superseder_num",
        "superseder_state",
        "pr_state",
        "pr_head",
        "superseded_head",
        "pr_title",
        "pr_additions",
        "pr_deletions",
        "pr_changed_files",
        "expect_closed",
        "expect_refused",
    ),
    [
        # omnibase_infra#6793 superseded-by omnibase_infra#6767 (MERGED) -> closed
        (
            "omnibase_infra",
            6793,
            "omnibase_infra",
            6767,
            "MERGED",
            "OPEN",
            "a1" * 20,
            "a1" * 20,
            "feat: some feature",
            5,
            3,
            2,
            True,
            False,
        ),
        # the internal repo's #1956 superseded-by its #1929 (MERGED) -> closed
        (
            _INTERNAL,
            1956,
            _INTERNAL,
            1929,
            "MERGED",
            "OPEN",
            "b2" * 20,
            "b2" * 20,
            "feat: internal change",
            8,
            4,
            3,
            True,
            False,
        ),
        # omnibase_infra#6564 superseded-by omnibase_infra#6565 (MERGED) -> closed
        (
            "omnibase_infra",
            6564,
            "omnibase_infra",
            6565,
            "MERGED",
            "OPEN",
            "c3" * 20,
            "c3" * 20,
            "feat: infra update",
            2,
            1,
            1,
            True,
            False,
        ),
        # omnimarket#6291 superseded-by omnimarket#6290 (OPEN, non-empty diff) -> refused
        (
            "omnimarket",
            6291,
            "omnimarket",
            6290,
            "OPEN",
            "OPEN",
            "d4" * 20,
            "d4" * 20,
            "feat: market change",
            15,
            7,
            4,
            False,
            True,
        ),
    ],
)
def test_recorded_2026_12_18(
    pr_repo,
    pr_num,
    superseder_repo,
    superseder_num,
    superseder_state,
    pr_state,
    pr_head,
    superseded_head,
    pr_title,
    pr_additions,
    pr_deletions,
    pr_changed_files,
    expect_closed,
    expect_refused,
):
    """Four recorded cases from 2026-12-18."""
    pr_ref = f"OmniNode-ai/{pr_repo}#{pr_num}"
    superseder_ref = f"OmniNode-ai/{superseder_repo}#{superseder_num}"
    pr_short = f"{pr_repo}#{pr_num}"
    superseder_short = f"{superseder_repo}#{superseder_num}"

    ledger = _ledger_with_terminal(
        "q-a",
        "OMN-REC",
        pr_short,
        superseder_short,
        superseded_head,
    )
    appender = ledger
    scm = FakeScm()

    scm.prs[pr_ref] = ModelLivePr(
        state=pr_state,
        head=pr_head,
        title=pr_title,
        additions=pr_additions,
        deletions=pr_deletions,
        changed_files=pr_changed_files,
    )
    scm.states[pr_ref] = pr_state
    scm.states[superseder_ref] = superseder_state

    handler = _make_handler(ledger, appender, scm)
    result = handler.handle(_make_command())

    if expect_closed:
        assert result.closed == (pr_ref,), (
            f"Expected {pr_ref} to be closed, got {result}"
        )
        assert result.refused == ()
        call_ops = [c[0] for c in scm.calls]
        assert call_ops == ["claim", "comment", "close"]
    else:
        assert result.refused != (), f"Expected refusal for {pr_ref}, got {result}"
        assert result.closed == ()
        # No write calls on the PR
        write_calls = [c for c in scm.calls if c[0] in ("claim", "comment", "close")]
        assert write_calls == []
        # Refusal reason should contain "not merged"
        refusal_entries = result.refused
        assert len(refusal_entries) >= 1
        reasons = [r[1] for r in refusal_entries]
        assert any("not merged" in r.lower() for r in reasons), (
            f"Expected 'not merged' in refusal reasons, got {reasons}"
        )


def test_close_refuses_when_pr_unreadable():
    """A failed live read refuses: nothing is closed on a guess."""
    head = "6" * 40
    ledger = _ledger_with_terminal(
        "q-a", "OMN-11", "omnibase_infra#950", "omnibase_infra#951", head
    )
    scm = FakeScm()
    result = _make_handler(ledger, ledger, scm).handle(_make_command())
    assert result.closed == ()
    assert [reason for _, reason in result.refused] == ["the PR could not be read live"]
    assert scm.calls == []


def test_close_skips_a_lane_whose_claim_names_no_pull_request():
    """A superseded TERMINAL of a lane with no pr= on its CLAIM is not this node's to act on."""
    head = "7" * 40
    ledger = InMemoryLedger(
        [
            "2026-12-18T22:00:00Z | CLAIM | lane=q-a | ticket=OMN-12 | text",
            "2026-12-18T22:30:00Z | TERMINAL | lane=q-a | ticket=OMN-12 | outcome=superseded"
            f" | superseded-by=omnibase_infra#951 | head={head} | text",
        ]
    )
    scm = FakeScm()
    result = _make_handler(ledger, ledger, scm).handle(_make_command())
    assert result.closed == ()
    assert result.refused == ()
    assert len(result.skipped) == 1
    assert scm.calls == []
