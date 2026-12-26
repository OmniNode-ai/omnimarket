# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The scheduled closer fills guard_facts for each candidate its bound source reads (OMN-28270, AC8).

The closer is built by ``bound_closer_parts`` over a real git clone and watcher state, with the ticket write
node answered in process. A passing candidate is set Done; each case that breaks one fact holds on that fact.
"""

from __future__ import annotations

import inspect
import json
import os
import subprocess
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env
from pydantic import JsonValue

from omnimarket.handlers.overlay_store import declared_source
from omnimarket.handlers.overlay_store.keep_list import KEEP_LIST_OVERLAY_ID
from omnimarket.handlers.overlay_store.snapshot_root import FileOverlaySnapshot
from omnimarket.models.model_ticket_io import ModelCreateTicketResult
from omnimarket.models.overlay_store import ModelOverlayStoreRecord, document_digest
from omnimarket.models.ticket_closer import (
    EnumCloserAction,
    ModelCloserVerifyReading,
    ModelCloserWriteReceipt,
    ModelTicketCloserResult,
)
from omnimarket.models.ticket_write_io import ModelTicketWriteRequest
from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_pr_sources import (
    clone_path,
)
from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_scope_overlay import (
    PACKAGED_OVERLAY,
    load_scope_overlay,
)
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers import (
    bound_profile,
)
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.handler_ticket_closer_scheduled import (
    HandlerTicketCloserScheduled,
)
from tests.nodes.node_ticket_closer_scheduled_effect.test_bound_profile import (
    T0,
    contract_schedule,
    tick,
)

pytestmark = pytest.mark.unit

TICKET = "OMN-28270"


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.email=t@example.invalid",
            "-c",
            "user.name=t",
            *args,
        ],
        capture_output=True,
        text=True,
        check=True,
        env=scrub_git_location_env(os.environ),
    ).stdout.strip()


def _write_record(root: Path, overlay_id: str, document: dict[str, JsonValue]) -> None:
    FileOverlaySnapshot(root).write(
        ModelOverlayStoreRecord(
            overlay_id=overlay_id,
            digest=document_digest(document),
            document=document,
            source_ref="x@1",
            loaded_by="loader",
            loaded_at=T0,
        ),
        written_at=T0,
    )


def _host_copy_of_exclusions(home: Path, excluded: list[str]) -> None:
    root = home / ".local" / "state" / "onex" / "overlay-store"
    _write_record(
        root,
        KEEP_LIST_OVERLAY_ID,
        {
            "kept": {
                "sprint_closer_exclusions": {"stale_after_s": 3600, "on_stale": "read"}
            }
        },
    )
    _write_record(
        root, "sprint_closer_exclusions", {"excluded_ticket_ids": list(excluded)}
    )


def _ticket(**over: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "status": "read",
        "ticket_id": TICKET,
        "ticket_status": "In Progress",
        "description_body": "## Acceptance criteria\n- [ ] AC1: it works\n",
        "relations_read": True,
        "children": [],
        "attachment_urls": [],
        "writer_id": "closer-actor",
        "state_history_read": True,
        "state_history": [],
    }
    fields.update(over)
    return ModelCreateTicketResult.model_validate(fields).model_dump(mode="json")


class _Verifier:
    def __init__(self, revision: str) -> None:
        self._revision = revision

    def verify(
        self, ticket_id: str, execution_audience: str
    ) -> ModelCloserVerifyReading:
        return ModelCloserVerifyReading(
            ticket_id=ticket_id,
            ran=True,
            total_checks=1,
            verified_count=1,
            behavior_proving_count=1,
            bound_criteria=("AC1",),
            head_revision=self._revision,
            exercises_running_system=True,
        )


class _Writer:
    def __init__(self) -> None:
        self.done: list[str] = []

    def mark_done(
        self, ticket_id: str, *, state: str, lane: str, evidence: str
    ) -> ModelCloserWriteReceipt:
        self.done.append(ticket_id)
        return ModelCloserWriteReceipt(ok=True)


async def _run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    ticket: Callable[[], dict[str, Any]] = _ticket,
    *,
    excluded: list[str] | None = None,
    host_copy: bool = True,
    watcher_prs: dict[str, Any] | None = None,
) -> tuple[ModelTicketCloserResult, _Writer]:
    scope = load_scope_overlay(PACKAGED_OVERLAY)
    home = tmp_path / "registry"
    home.mkdir()
    clone = clone_path(home, scope.pr_repositories[0])
    clone.mkdir(parents=True, exist_ok=True)
    branch = scope.pr_repositories[0].default_branch
    _git(clone, "init", "-q", "-b", branch)
    _git(clone, "commit", "-q", "--allow-empty", "-m", f"{TICKET}: change (#1)")
    sha = _git(clone, "rev-parse", "HEAD")
    _git(clone, "update-ref", f"refs/remotes/origin/{branch}", sha)

    state = home / ".claude_scratch" / "pr-watcher" / "state.json"
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text(
        json.dumps(
            {
                "schema": scope.watcher_state_schema,
                "repos": {},
                "prs": watcher_prs or {},
                "last_tick": "2026-11-13T11:59:00Z",
                "last_full_resync": "2026-11-13T11:30:00Z",
                "merges": {
                    "r#1": {
                        "title": f"{TICKET}: change",
                        "merged_at": "2026-11-12T10:00:00Z",
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(
        declared_source,
        "resolve_declared_overlay_store",
        inspect.unwrap(declared_source.resolve_declared_overlay_store),
    )
    monkeypatch.setenv("HOME", str(tmp_path))
    if host_copy:
        _host_copy_of_exclusions(tmp_path, excluded or [])

    def call(request: ModelTicketWriteRequest) -> SimpleNamespace:
        return SimpleNamespace(failed=False, payload={"result": ticket()})

    class _NoOpenPrs:
        def __init__(self, *_: object) -> None:
            pass

        def open_for(self, ticket_ids: frozenset[str]) -> frozenset[str]:
            return frozenset()

    monkeypatch.setattr(bound_profile, "load_scope_overlay", lambda: scope)
    monkeypatch.setattr(bound_profile, "bus_ticket_call", lambda **_: call)
    monkeypatch.setattr(bound_profile, "GatewayOpenPullRequests", _NoOpenPrs)

    schedule = contract_schedule()
    parts = bound_profile.bound_closer_parts(
        schedule, {"TEST_HOME": str(home)}, clock=lambda: T0
    )
    writer = _Writer()
    handler = HandlerTicketCloserScheduled(
        schedule=schedule,
        source=parts.source,
        verifier=_Verifier(sha),
        writer=writer,
    )
    result = await handler.handle(tick(T0))
    assert result is not None
    return result, writer


async def test_a_passing_candidate_is_set_done(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result, writer = await _run(tmp_path, monkeypatch)
    assert [(o.action, o.unmet) for o in result.outcomes] == [
        (EnumCloserAction.FLIPPED_DONE, ())
    ]
    assert writer.done == [TICKET]


@pytest.mark.parametrize(
    ("over", "unmet"),
    [
        (
            {"children": [{"ticket_id": "OMN-2", "state_type": "started"}]},
            "children:open",
        ),
        ({"relations_read": False, "children": None}, "children:unread"),
        ({"attachment_urls": None}, "cited-prs:unread"),
        ({"state_history_read": False, "state_history": None}, "history:unread"),
        (
            {
                "description_body": "## Acceptance criteria\n- [ ] AC1: it works\nSee OmniNode-ai/omnimarket#999\n"
            },
            "cited-prs:unread",
        ),
    ],
    ids=[
        "open-child",
        "children-unread",
        "attachments-unread",
        "history-unread",
        "cited-pr-unread",
    ],
)
async def test_a_failed_fact_holds_the_candidate_naming_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    over: dict[str, Any],
    unmet: str,
) -> None:
    result, writer = await _run(tmp_path, monkeypatch, lambda: _ticket(**over))
    assert result.outcomes[0].action is EnumCloserAction.HELD
    assert result.outcomes[0].unmet == (unmet,)
    assert writer.done == []


async def test_a_cited_pull_request_the_watcher_reads_open_holds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result, writer = await _run(
        tmp_path,
        monkeypatch,
        lambda: _ticket(
            description_body="## Acceptance criteria\n- [ ] AC1: it works\nSee OmniNode-ai/omnimarket#999\n"
        ),
        watcher_prs={
            "p": {
                "facts": {
                    "repo": "omnimarket",
                    "number": 999,
                    "state": "OPEN",
                    "title": "unrelated",
                }
            }
        },
    )
    assert result.outcomes[0].unmet == ("cited-prs:open",)
    assert writer.done == []


@pytest.mark.parametrize(
    ("excluded", "host_copy", "unmet"),
    [([TICKET], True, "exclusion:listed"), (None, False, "exclusion:unread")],
    ids=["listed", "unread"],
)
async def test_the_exclusion_list_holds_before_any_other_fact(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    excluded: list[str] | None,
    host_copy: bool,
    unmet: str,
) -> None:
    result, writer = await _run(
        tmp_path, monkeypatch, excluded=excluded, host_copy=host_copy
    )
    assert result.outcomes[0].unmet == (unmet,)
    assert writer.done == []
