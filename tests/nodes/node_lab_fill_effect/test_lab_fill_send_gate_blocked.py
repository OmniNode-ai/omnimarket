# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The send gate refuses a re-send whose ticket's newest TERMINAL ended blocked on a hook of the line's repo (OMN-27371).

The recorded rows are the TERMINAL rows of the lanes that ended blocked on a repository hook on 2026-12-15 and were
re-sent: the same hook refused the re-send because nothing turned the blocker text into a refusal.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from omnimarket.handlers.rules_lab_fill_closer import (
    CLOSER_EXEMPT_KINDS,
    terminal_rows_from_ledger,
)
from omnimarket.nodes.node_lab_fill_effect.handlers.handler_lab_fill_send_gate import (
    HandlerLabFillSendGate,
)
from omnimarket.nodes.node_lab_fill_effect.models.model_lab_fill_send_gate import (
    EnumLabFillSendVerdict,
    ModelLabFillSendGateRequest,
)
from omnimarket.nodes.node_lab_fill_effect.protocols import LabFillPortError
from omnimarket.nodes.node_lab_fill_effect.protocols.local_lab_fill_adapters import (
    LocalOwnerReader,
)
from omnimarket.nodes.node_lab_fill_effect.protocols.local_lab_fill_merged_history import (
    LocalMergedHistory,
)

from .fakes import FakeMerged, FakeRunner
from .test_lab_fill_send import _request, _sender
from .test_merged_history_lab_fill import SETTINGS, _clone, _git

pytestmark = pytest.mark.unit

HOOK = "ticket-contract-prerequisite"
# A merged PR that names the ticket routes a ticket-kind line to the closer before this check; a closer-exempt kind reaches it.
EXEMPT_KIND = CLOSER_EXEMPT_KINDS[0]
# The recorded TERMINAL of q-mechlandscope-2200c (ticket OMN-19998), trimmed to the cells the rule reads.
BLOCKED_19998 = (
    "2026-12-15T20:30:48Z | TERMINAL | lane=q-mechlandscope-2200c | ticket=OMN-19998 | friction=none | outcome=blocked | "
    "host=host_a | blocker=ticket-contract-prerequisite refuses a new dod_evidence item on umbrella contract OMN-19998 "
    "without a child-ticket title or an `Umbrella evidence:` PR-body line; hook-preflight rounds exhausted | via=bus:host_a"
)
# The recorded TERMINAL of q-owprove2-2240r (ticket OMN-27653).
BLOCKED_27653 = (
    "2026-12-15T21:25:06Z | TERMINAL | lane=q-owprove2-2240r | ticket=OMN-27653 | friction=none | outcome=blocked | "
    "host=host_b | blocker=`ticket-contract-prerequisite` requires the integration-proof item that the brief says to remove. "
    "| via=bus:host_a"
)
DONE_19998 = "2026-12-15T22:00:00Z | TERMINAL | lane=q-other-0001c | ticket=OMN-19998 | outcome=done | via=bus:host_a"
BLOCKED_AT = "2026-12-15T20:30:48Z"


def _gate(
    ledger: tuple[str, ...],
    *,
    ticket: str = "OMN-19998",
    brief: str = "TASK: x",
    hooks: tuple[str, ...] = (HOOK, "ruff", "mypy"),
    merged_prs: tuple[str, ...] = (),
    merged_at: dict[str, str] | None = None,
    repo: str = "repo_a",
    kind: str = "ticket",
) -> tuple[EnumLabFillSendVerdict, str]:
    result = HandlerLabFillSendGate().handle(
        ModelLabFillSendGateRequest(
            ticket=ticket,
            kind=kind,
            brief=brief,
            host="host_a",
            repo=repo,
            terminal_rows=tuple(
                r for r in terminal_rows_from_ledger(ledger) if r.ticket == ticket
            ),
            repo_hook_ids=hooks,
            merged_prs=merged_prs,
            merged_at=merged_at or {},
        )
    )
    return result.verdict, result.detail


def test_blocked_on_a_repo_hook_is_refused_naming_hook_and_blocker() -> None:
    verdict, detail = _gate((BLOCKED_19998,))
    assert verdict is EnumLabFillSendVerdict.GATE_BLOCKED
    assert HOOK in detail
    assert "Umbrella evidence" in detail


def test_the_second_recorded_blocked_row_is_refused() -> None:
    verdict, detail = _gate((BLOCKED_27653,), ticket="OMN-27653")
    assert verdict is EnumLabFillSendVerdict.GATE_BLOCKED
    assert HOOK in detail


def test_blocker_naming_no_hook_of_the_repo_is_sent() -> None:
    verdict, _ = _gate((BLOCKED_19998,), hooks=("ruff", "mypy"))
    assert verdict is EnumLabFillSendVerdict.SEND


def test_a_hook_id_inside_a_longer_id_is_not_a_match() -> None:
    verdict, _ = _gate((BLOCKED_19998,), hooks=("ticket-contract",))
    assert verdict is EnumLabFillSendVerdict.SEND


def test_a_ticket_with_no_blocked_row_is_sent() -> None:
    verdict, _ = _gate(())
    assert verdict is EnumLabFillSendVerdict.SEND


def test_a_newer_terminal_ending_done_is_sent() -> None:
    verdict, _ = _gate((BLOCKED_19998, DONE_19998))
    assert verdict is EnumLabFillSendVerdict.SEND


def test_a_blocked_row_for_another_ticket_is_not_read() -> None:
    verdict, _ = _gate((BLOCKED_27653,), ticket="OMN-19998")
    assert verdict is EnumLabFillSendVerdict.SEND


def test_gate_cleared_by_a_pr_merged_after_the_block_is_sent() -> None:
    verdict, _ = _gate(
        (BLOCKED_19998,),
        brief=f"TASK: x\nGate cleared: {HOOK} repo_a#12\n",
        merged_prs=("repo_a#12",),
        merged_at={"repo_a#12": "2026-12-15T23:00:00Z"},
        kind=EXEMPT_KIND,
    )
    assert verdict is EnumLabFillSendVerdict.SEND


def test_gate_cleared_by_a_pr_merged_before_the_block_is_refused() -> None:
    verdict, _ = _gate(
        (BLOCKED_19998,),
        brief=f"TASK: x\nGate cleared: {HOOK} repo_a#12\n",
        merged_prs=("repo_a#12",),
        merged_at={"repo_a#12": "2026-12-15T10:00:00Z"},
        kind=EXEMPT_KIND,
    )
    assert verdict is EnumLabFillSendVerdict.GATE_BLOCKED


def test_gate_cleared_by_a_pr_not_in_merged_prs_is_refused() -> None:
    verdict, _ = _gate(
        (BLOCKED_19998,),
        brief=f"TASK: x\nGate cleared: {HOOK} repo_a#12\n",
        merged_prs=(),
        merged_at={"repo_a#12": "2026-12-15T23:00:00Z"},
        kind=EXEMPT_KIND,
    )
    assert verdict is EnumLabFillSendVerdict.GATE_BLOCKED


def test_gate_cleared_with_no_merge_time_read_is_refused() -> None:
    verdict, _ = _gate(
        (BLOCKED_19998,),
        brief=f"TASK: x\nGate cleared: {HOOK} repo_a#12\n",
        merged_prs=("repo_a#12",),
        kind=EXEMPT_KIND,
    )
    assert verdict is EnumLabFillSendVerdict.GATE_BLOCKED


def test_gate_cleared_naming_another_hook_is_refused() -> None:
    verdict, _ = _gate(
        (BLOCKED_19998,),
        brief="TASK: x\nGate cleared: ruff repo_a#12\n",
        merged_prs=("repo_a#12",),
        merged_at={"repo_a#12": "2026-12-15T23:00:00Z"},
        kind=EXEMPT_KIND,
    )
    assert verdict is EnumLabFillSendVerdict.GATE_BLOCKED


def test_send_step_refuses_a_blocked_ticket_and_launches_nothing(
    tmp_path: Path,
) -> None:
    """The caller path: the launch step reads the rows and the repo's hooks from its ports and the gate refuses."""
    runner = FakeRunner()
    blocked = terminal_rows_from_ledger((BLOCKED_19998.replace("OMN-19998", "OMN-9"),))
    merged = FakeMerged(terminals=blocked, hook_ids={"repo_a": (HOOK, "ruff")})
    result = _sender(runner, merged).handle(_request(tmp_path, host="host_a"))
    assert (result.detached, result.skipped) == (False, "gate-blocked")
    assert HOOK in result.detail
    assert runner.calls == []


def test_hook_ids_are_read_from_the_default_branch_tip_of_the_clone(
    tmp_path: Path,
) -> None:
    clone = _clone(tmp_path, "repo_a", ["init"])
    (clone / ".pre-commit-config.yaml").write_text(
        "repos:\n- repo: local\n  hooks:\n  - id: ruff\n  - id: ticket-contract-prerequisite\n",
        encoding="utf-8",
    )
    _git(clone, "add", ".")
    _git(clone, "commit", "-q", "-m", "config")
    _git(clone, "update-ref", "refs/remotes/origin/dev", "HEAD")
    history = LocalMergedHistory(SETTINGS, root=tmp_path)
    assert history.hook_ids("OmniNode-ai/repo_a") == (
        "ruff",
        "ticket-contract-prerequisite",
    )


def test_hook_ids_unreadable_is_refused_not_empty(tmp_path: Path) -> None:
    _clone(tmp_path, "repo_a", ["init"])
    history = LocalMergedHistory(SETTINGS, root=tmp_path)
    with pytest.raises(LabFillPortError, match=r"no \.pre-commit-config\.yaml"):
        history.hook_ids("repo_a")
    with pytest.raises(LabFillPortError, match="no clone of repo_z"):
        history.hook_ids("repo_z")


def test_merged_at_reads_the_watcher_merge_time(tmp_path: Path) -> None:
    state = tmp_path / "state.json"
    state.write_text(
        json.dumps(
            {
                "schema": 1,
                "last_tick": datetime.now(UTC).isoformat(),
                "prs": {
                    "a": {
                        "facts": {
                            "repo": "OmniNode-ai/Repo_A",
                            "number": 12,
                            "state": "MERGED",
                            "merged_at": "2026-12-15T23:00:00Z",
                        }
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    found = LocalOwnerReader().watcher_merged_at(str(state), ("repo_a#12", "repo_a#13"))
    assert found == {"repo_a#12": "2026-12-15T23:00:00Z"}
