# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The mac-step open-step reader: STATUS rows with kind=mac-step that lack a later CLAIM are returned as open steps."""

from __future__ import annotations

import pytest

from omnimarket.models.mac_step.model_mac_step import (
    ModelMacStepRequest,
    ModelMacStepResult,
)
from omnimarket.nodes.node_mac_step_compute.handlers.handler_mac_step import (
    HandlerMacStep,
)

pytestmark = pytest.mark.unit

NOW = "2026-12-14T19:00:00Z"


def _mac_step_line(
    *,
    ts: str = "2026-12-14T18:00:00Z",
    lane: str = "fill",
    ticket: str = "OMN-9",
    step_id: str = "q-1",
    repo: str = "repo_a",
    terms: str = "launchctl,plist",
    brief_sha: str = "abc123def456",
    req: str = "uuid-1",
    via: str = "bus:q-1",
    text: str = "install the plist",
) -> str:
    return (
        f"{ts} | STATUS | lane={lane} | ticket={ticket} | kind=mac-step "
        f"| step={step_id} | repo={repo} | terms={terms} | brief-sha={brief_sha} "
        f"| req={req} | via={via} | {text}"
    )


def _claim_line(
    *,
    ts: str = "2026-12-14T18:30:00Z",
    lane: str = "fill",
    ticket: str = "OMN-9",
    step_id: str = "q-1",
) -> str:
    return f"{ts} | CLAIM | lane={lane} | ticket={ticket} | item=mac-step:{step_id}"


def _terminal_line(
    *,
    ts: str = "2026-12-14T18:45:00Z",
    lane: str = "fill",
    closes_claim: str = "2026-12-14T18:30:00Z",
) -> str:
    return f"{ts} | TERMINAL | lane={lane} | closes-CLAIM={closes_claim} | outcome=done"


def _make_request(
    *,
    ledger_lines: tuple[str, ...] = (),
    now: str = NOW,
    limit: int = 10,
    stale_after_s: int = 86400,
) -> ModelMacStepRequest:
    return ModelMacStepRequest(
        ledger_lines=ledger_lines,
        now=now,
        limit=limit,
        stale_after_s=stale_after_s,
    )


def _handle(request: ModelMacStepRequest) -> ModelMacStepResult:
    handler = HandlerMacStep()
    return handler.handle(request)


# ── 1. a mac-step row with no later CLAIM is open and fields are parsed ──────


def test_mac_step_without_claim_is_open_and_fields_parsed() -> None:
    ledger = (
        _mac_step_line(
            ts="2026-12-14T18:00:00Z",
            step_id="q-1",
            ticket="OMN-9",
            repo="repo_a",
            terms="launchctl,plist",
            brief_sha="abc123def456",
            text="install the plist",
        ),
    )
    request = _make_request(ledger_lines=ledger)
    result = _handle(request)

    assert result.open_count == 1
    assert len(result.open_steps) == 1
    step = result.open_steps[0]
    assert step.step_id == "q-1"
    assert step.ticket == "OMN-9"
    assert step.repo == "repo_a"
    assert step.terms == ("launchctl", "plist")
    assert step.brief_sha == "abc123def456"
    assert step.text == "install the plist"
    assert step.written_at == "2026-12-14T18:00:00Z"


# ── 2. a mac-step with a later CLAIM (still open) is not returned ────────────


def test_mac_step_with_open_claim_is_not_returned() -> None:
    ledger = (
        _mac_step_line(ts="2026-12-14T18:00:00Z", step_id="q-1"),
        _claim_line(ts="2026-12-14T18:30:00Z", step_id="q-1"),
    )
    request = _make_request(ledger_lines=ledger)
    result = _handle(request)

    assert result.open_count == 0
    assert result.open_steps == ()


# ── 3. a mac-step with a later CLAIM closed by TERMINAL is not returned ──────


def test_mac_step_with_closed_claim_is_not_returned() -> None:
    ledger = (
        _mac_step_line(ts="2026-12-14T18:00:00Z", step_id="q-1"),
        _claim_line(ts="2026-12-14T18:30:00Z", step_id="q-1"),
        _terminal_line(ts="2026-12-14T18:45:00Z", closes_claim="2026-12-14T18:30:00Z"),
    )
    request = _make_request(ledger_lines=ledger)
    result = _handle(request)

    assert result.open_count == 0
    assert result.open_steps == ()


# ── 4. a CLAIM earlier than the mac-step does not close the step ─────────────


def test_earlier_claim_does_not_close_step() -> None:
    ledger = (
        _claim_line(ts="2026-12-14T17:30:00Z", step_id="q-1"),
        _mac_step_line(ts="2026-12-14T18:00:00Z", step_id="q-1"),
    )
    request = _make_request(ledger_lines=ledger)
    result = _handle(request)

    assert result.open_count == 1
    assert result.open_steps[0].step_id == "q-1"


# ── 5. a CLAIM with a different step id does not close the step ──────────────


def test_claim_with_different_step_id_does_not_close_step() -> None:
    ledger = (
        _mac_step_line(ts="2026-12-14T18:00:00Z", step_id="q-1"),
        _claim_line(ts="2026-12-14T18:30:00Z", step_id="q-2"),
    )
    request = _make_request(ledger_lines=ledger)
    result = _handle(request)

    assert result.open_count == 1
    assert result.open_steps[0].step_id == "q-1"


# ── 6. a TERMINAL of another lane closing a time no CLAIM has leaves the step open ──


def test_terminal_naming_no_claim_does_not_close_step() -> None:
    ledger = (
        _mac_step_line(ts="2026-12-14T18:00:00Z", step_id="q-1"),
        _terminal_line(
            ts="2026-12-14T18:45:00Z",
            lane="other",
            closes_claim="2026-12-14T18:30:00Z",
        ),
    )
    request = _make_request(ledger_lines=ledger)
    result = _handle(request)

    assert result.open_count == 1
    assert result.open_steps[0].step_id == "q-1"


# ── 7. duplicate mac-step rows for the same id count once (oldest wins) ──────


def test_duplicate_mac_step_rows_count_once_oldest_wins() -> None:
    ledger = (
        _mac_step_line(
            ts="2026-12-14T17:00:00Z",
            step_id="q-1",
            text="first text",
            brief_sha="aaa111bbb222",
        ),
        _mac_step_line(
            ts="2026-12-14T18:00:00Z",
            step_id="q-1",
            text="second text",
            brief_sha="ccc333ddd444",
        ),
    )
    request = _make_request(ledger_lines=ledger)
    result = _handle(request)

    assert result.open_count == 1
    assert len(result.open_steps) == 1
    assert result.open_steps[0].step_id == "q-1"
    assert result.open_steps[0].text == "first text"
    assert result.open_steps[0].brief_sha == "aaa111bbb222"
    assert result.open_steps[0].written_at == "2026-12-14T17:00:00Z"


# ── 8. oldest first, capped by limit; open_count counts all; capped is True ──


def test_oldest_first_capped_by_limit() -> None:
    ledger = tuple(
        _mac_step_line(ts=f"2026-12-14T{10 + i}:00:00Z", step_id=f"q-{i}")
        for i in range(1, 6)
    )
    request = _make_request(ledger_lines=ledger, limit=3)
    result = _handle(request)

    assert result.open_count == 5
    assert result.capped is True
    assert len(result.open_steps) == 3
    assert result.open_steps[0].step_id == "q-1"
    assert result.open_steps[1].step_id == "q-2"
    assert result.open_steps[2].step_id == "q-3"


# ── 9. when all steps fit within limit, capped is False ──────────────────────


def test_all_steps_fit_within_limit_capped_is_false() -> None:
    ledger = (
        _mac_step_line(ts="2026-12-14T18:00:00Z", step_id="q-1"),
        _mac_step_line(ts="2026-12-14T18:10:00Z", step_id="q-2"),
    )
    request = _make_request(ledger_lines=ledger, limit=10)
    result = _handle(request)

    assert result.open_count == 2
    assert result.capped is False
    assert len(result.open_steps) == 2


# ── 10. stale is True when age_s >= stale_after_s (boundary is stale) ────────


def test_stale_boundary_is_stale() -> None:
    # now = 2026-12-14T19:00:00Z, row at 2026-12-13T19:00:00Z → age = 86400s
    ledger = (_mac_step_line(ts="2026-12-13T19:00:00Z", step_id="q-1"),)
    request = _make_request(
        ledger_lines=ledger, now="2026-12-14T19:00:00Z", stale_after_s=86400
    )
    result = _handle(request)

    assert result.open_count == 1
    step = result.open_steps[0]
    assert step.age_s == 86400
    assert step.stale is True


# ── 11. stale is False when age_s < stale_after_s ────────────────────────────


def test_not_stale_below_threshold() -> None:
    # now = 2026-12-14T19:00:00Z, row at 2026-12-14T18:00:00Z → age = 3600s
    ledger = (_mac_step_line(ts="2026-12-14T18:00:00Z", step_id="q-1"),)
    request = _make_request(
        ledger_lines=ledger, now="2026-12-14T19:00:00Z", stale_after_s=86400
    )
    result = _handle(request)

    assert result.open_count == 1
    step = result.open_steps[0]
    assert step.age_s == 3600
    assert step.stale is False


# ── 12. lane_brief contains step text, ticket, repo, terms, and closing rule ─


def test_lane_brief_is_stand_alone() -> None:
    ledger = (
        _mac_step_line(
            ts="2026-12-14T18:00:00Z",
            step_id="q-1",
            ticket="OMN-9",
            repo="repo_a",
            terms="launchctl,plist",
            text="install the plist",
        ),
    )
    request = _make_request(ledger_lines=ledger)
    result = _handle(request)

    assert result.open_count == 1
    brief = result.open_steps[0].lane_brief
    assert "install the plist" in brief
    assert "OMN-9" in brief
    assert "repo_a" in brief
    assert "launchctl" in brief
    assert "plist" in brief
    assert "item=mac-step:q-1" in brief
    assert "closes-CLAIM=" in brief


# ── 13. rows of other kinds are ignored ──────────────────────────────────────


def test_rows_of_other_kinds_are_ignored() -> None:
    ledger = (
        "2026-12-14T18:00:00Z | STATUS | lane=fill | ticket=OMN-9 | kind=other | step=q-1 | repo=repo_a | terms=a,b | brief-sha=abc123def456 | req=uuid-1 | via=bus:q-1 | some text",
        "junk line without pipes",
        "",
        "   ",
    )
    request = _make_request(ledger_lines=ledger)
    result = _handle(request)

    assert result.open_count == 0
    assert result.open_steps == ()
    assert result.capped is False


# ── 14. no rows give an empty result ─────────────────────────────────────────


def test_no_rows_gives_empty_result() -> None:
    request = _make_request()
    result = _handle(request)

    assert result.open_count == 0
    assert result.open_steps == ()
    assert result.capped is False


# ── 15. deterministic: two identical invocations produce identical results ───


def test_deterministic_output() -> None:
    ledger = (
        _mac_step_line(ts="2026-12-14T18:00:00Z", step_id="q-1"),
        _mac_step_line(ts="2026-12-14T18:10:00Z", step_id="q-2"),
    )
    request = _make_request(ledger_lines=ledger)

    result1 = _handle(request)
    result2 = _handle(request)

    assert result1 == result2


# ── 16. mixed ledger: some open, some claimed, some other kind ───────────────


def test_mixed_ledger_returns_only_unclaimed_mac_steps() -> None:
    ledger = (
        _mac_step_line(ts="2026-12-14T17:00:00Z", step_id="q-1"),
        _mac_step_line(ts="2026-12-14T17:30:00Z", step_id="q-2"),
        _claim_line(ts="2026-12-14T17:45:00Z", step_id="q-2"),
        _mac_step_line(ts="2026-12-14T18:00:00Z", step_id="q-3"),
        "2026-12-14T18:05:00Z | STATUS | lane=fill | ticket=OMN-9 | kind=other | step=q-4 | repo=repo_a | terms=a | brief-sha=aaa111bbb222 | req=uuid-4 | via=bus:q-4 | other text",
    )
    request = _make_request(ledger_lines=ledger)
    result = _handle(request)

    assert result.open_count == 2
    assert len(result.open_steps) == 2
    assert result.open_steps[0].step_id == "q-1"
    assert result.open_steps[1].step_id == "q-3"
    assert result.capped is False
