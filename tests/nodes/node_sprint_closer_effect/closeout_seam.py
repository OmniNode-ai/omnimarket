# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The closer's production wiring over a throwaway registry root (OMN-28273).

``runtime_sprint_closer.live_sources`` builds every reader and hands in the decision node; before it existed the
closer ran on ``live_sources_from_env`` alone, which this falls back to so that at the merge base the cases fail on
the Done written and not at import. Only Linear (under the real ticket write node), the verifier process
and the bus read of integration rows are replaced; the watcher state, the repository clone, the scope overlay, the
stored verdicts are real files the sources read, and the exclusion list is a record of an in-memory settings store.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import subprocess
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest
import yaml
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.enums.enum_dod_verify_status import EnumDodVerifyStatus
from omnimarket.handlers.declared_repositories import PACKAGED_OVERLAY
from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore
from omnimarket.models.model_dod_verify_state import (
    EnumEvidenceCheckStatus,
    EnumProductCloneFreshness,
    ModelDodVerifyState,
    ModelEvidenceCheckResult,
    ModelProductCloneResolution,
)
from omnimarket.models.model_ticket_io import ModelTicketStateTransition
from omnimarket.models.runtime_proof.model_runtime_proof_close import (
    EnumRuntimeReceiptKind,
    ModelRuntimeReceipt,
)
from omnimarket.nodes.node_create_ticket.handlers.handler_create_ticket import (
    HandlerCreateTicket,
)
from omnimarket.nodes.node_linear_ticket_write_effect.handlers.handler_linear_ticket_write import (
    HandlerLinearTicketWriteEffect,
)
from omnimarket.nodes.node_sprint_closer_effect import runtime_sprint_closer
from omnimarket.nodes.node_sprint_closer_effect.handlers import sprint_closer_sources
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_lab_reading import (
    change_revision,
    merged_changes_of,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_sources import (
    LiveSprintCloserSources,
    live_sources_from_env,
    map_dod_checks,
)
from omnimarket.nodes.node_sprint_closer_effect.models import (
    EnumAuthorshipSource,
    ModelAuthorshipAsk,
    ModelAuthorshipRead,
    ModelAuthorshipRecord,
    ModelSprintCloserPlan,
    ModelTicketOutcome,
    ModelWorkClaim,
)
from tests.nodes.node_create_ticket.test_compact_result import _Resolver
from tests.nodes.node_sprint_closer_effect import closer_seam

TICKET = "OMN-1"
CLOSER_ACTOR = "closer-actor"
# The verifier run whose check a second reading judges, and the words of that check.
CHECK_RUN = "5b0e5a4c-1111-4222-8333-444455556666"
CHECK_WORDS = "uv run pytest tests/test_one.py -q"
MERGED_REF = "OmniNode-ai/omnimarket#7"
DESCRIPTION = closer_seam.one_criterion()
VERDICT_FILE = "closer-done-verdicts.json"
EXCLUSION_SETTING = "sprint_closer_exclusions"
# The counters of the passing run the fake verifier answers with.
COUNTS = {
    "total_checks": 1,
    "verified_count": 1,
    "failed_count": 0,
    "non_probative_count": 0,
    "behavior_proving_count": 1,
}


class Linear(closer_seam.Linear):
    """One ticket in Linear with children, attachments and history; a name in ``broken`` fails that read."""

    def __init__(
        self,
        description: str = DESCRIPTION,
        *,
        children: tuple[tuple[str, str], ...] = (),
        attachments: tuple[str, ...] = (),
        reopened: bool = False,
        broken: tuple[str, ...] = (),
    ) -> None:
        super().__init__(description)
        self.children = children
        self.attachments = attachments
        self.broken = broken
        if reopened:
            self.reopen()

    def reopen(self) -> None:
        """A Done the closer wrote, taken back by a person."""
        self.state = "In Review"
        self.history = [
            ModelTicketStateTransition(
                from_state=a,
                from_type=a,
                to_state=b,
                to_type=b,
                at=datetime(2026, 12, day, tzinfo=UTC),
                actor_id=actor,
            )
            for day, (a, b, actor) in enumerate(
                (
                    ("started", "completed", CLOSER_ACTOR),
                    ("completed", "started", "person"),
                ),
                start=1,
            )
        ]

    def _check(self, name: str) -> None:
        if name in self.broken:
            raise LookupError(name)

    def read_state_history(self, ticket_id: str) -> list[ModelTicketStateTransition]:
        self._check("history")
        return super().read_state_history(ticket_id)

    def read_relations(self, ticket_id: str) -> tuple[list[Any], list[str]]:
        self._check("relations")
        return (
            [{"ticket_id": i, "state_type": s} for i, s in self.children],
            list(self.attachments),
        )

    def viewer_id(self) -> str:
        self._check("writer")
        return CLOSER_ACTOR


class Dod:
    """The verifier process: one passing behaviour check that reads the running system."""

    def __init__(self, revision: str, *, state_unread: bool = False) -> None:
        now = datetime.now(UTC)
        self.state = ModelDodVerifyState(
            correlation_id=CHECK_RUN,
            ticket_id=TICKET,
            status=EnumDodVerifyStatus.VERIFIED,
            contract_repository="OmniNode-ai/omnimarket",
            contract_commit_sha=revision,
            contract_repo_path="contracts/OMN-1.yaml",
            started_at=now,
            completed_at=now,
            checks=[
                ModelEvidenceCheckResult(
                    evidence_id="c1",
                    description="the test",
                    status=EnumEvidenceCheckStatus.VERIFIED,
                    binds_ac=("AC1",),
                    proof_class="behavior",
                    test_commands=(CHECK_WORDS,),
                    product_clones=(
                        ModelProductCloneResolution(
                            repo_root="omnimarket",
                            freshness=EnumProductCloneFreshness.FRESH,
                            head_sha=revision,
                        ),
                    ),
                )
            ],
            readback_proving_count=1,
            **COUNTS,
        ).model_dump(mode="json")
        self.state_unread = state_unread

    def run(self, ticket_id: str, deadline: float | None = None) -> Any:
        return map_dod_checks(self.state)

    def verdict_state(self, ticket_id: str) -> dict[str, Any] | None:
        return None if self.state_unread else self.state


def at(hours: float) -> str:
    return (datetime.now(UTC) + timedelta(hours=hours)).isoformat()


REPOSITORY = "OmniNode-ai/omnimarket"
# The lab command the contract states, and the unit a lab host ran it as.
COMMAND = (
    f"onex lab-work run --bus-lane dev --repo {REPOSITORY} "
    f'--sha "$(git rev-parse HEAD)" --lane x -- {CHECK_WORDS}'
)
UNIT = "lw-0000000000000001"


def words_digest(*commands: str) -> str:
    """The digest a reader records: the typed, ordered list of the exact command bytes."""
    typed = json.dumps(
        ["check-words-v2", list(commands)], ensure_ascii=False, separators=(",", ":")
    )
    return hashlib.sha256(typed.encode("utf-8")).hexdigest()


def unit(
    sha: str,
    *,
    unit_id: str = UNIT,
    repo: str = REPOSITORY,
    hours: float = -0.5,
    status: str = "completed",
    exit_code: int | None = 0,
    words: str = CHECK_WORDS,
) -> tuple[bytes, bytes]:
    """The receipt and the request of one lab unit, as a host and its caller publish them."""
    request = {
        "work_unit_id": unit_id,
        "target_host": "a-lab-host",
        "repo": repo,
        "commit_sha": sha,
        "argv": words.split(" "),
        "lane": "recorder-lane",
    }
    receipt = {
        **{k: v for k, v in request.items() if k != "argv"},
        "host": "a-lab-host",
        "status": status,
        "duration_seconds": 5.0,
        **({} if exit_code is None else {"exit_code": exit_code}),
    }
    stamp = at(hours)

    def published(payload: dict[str, Any]) -> bytes:
        return json.dumps({"envelope_timestamp": stamp, "payload": payload}).encode()

    return published(receipt), published(request)


def needs_lab(dod: Dod, lab_commands: Sequence[str] = (COMMAND,)) -> None:
    """Make the verifier's check one that needs a lab host: it starts none of it and a recorded run answers it."""
    dod.state["checks"][0].update(
        status="skipped", test_commands=[], lab_commands=list(lab_commands)
    )
    dod.state.update(
        status="skipped",
        verified_count=0,
        skipped_count=1,
        behavior_proving_count=0,
        readback_proving_count=0,
    )


def _git(clone: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(clone), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        check=True,
        capture_output=True,
        text=True,
        env=scrub_git_location_env(os.environ),
    ).stdout.strip()


def watcher_pr(number: int, state: str, title: str) -> dict[str, Any]:
    return {
        "facts": {
            "state": state,
            "repo": "omnimarket",
            "number": number,
            "title": title,
            "head_ref": f"branch-{number}",
            "merged_at": "2026-12-20T00:00:00Z" if state == "MERGED" else None,
        }
    }


class LabPass:
    """The lab-pass receipt of the dev build: it ran the repository's own merge."""

    def __init__(self, sha: str) -> None:
        self.sha = sha

    def read(self) -> tuple[ModelRuntimeReceipt, ...]:
        return (
            ModelRuntimeReceipt(
                kind=EnumRuntimeReceiptKind.LAB_PASS, passed=True, revision=self.sha
            ),
        )


class World:
    """A registry root with one repository, one merged pull request naming the ticket and every stored source."""

    def __init__(self, root: Path, environment: pytest.MonkeyPatch) -> None:
        self.environment = environment
        self.home = root / "home"
        self.state_dir = root / "state"
        self.store = InMemoryOverlayStore()
        self._loads = 0
        self.watcher_path = root / "watcher.json"
        self.clone = self.home / "omnimarket"
        self.clone.mkdir(parents=True)
        self.state_dir.mkdir()
        _git(self.clone, "init", "-q")
        # The repository's whole name is read from the clone's origin; nothing is fetched from it.
        _git(
            self.clone,
            "remote",
            "add",
            "origin",
            "https://github.com/OmniNode-ai/omnimarket.git",
        )
        _git(
            self.clone,
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            f"fix({TICKET}): the work (#7)",
        )
        self.sha = _git(self.clone, "rev-parse", "HEAD")
        _git(self.clone, "update-ref", "refs/remotes/origin/dev", self.sha)
        scope = yaml.safe_load(PACKAGED_OVERLAY.read_text(encoding="utf-8"))
        scope["pr_repositories"] = [
            {
                "name": "omnimarket",
                "default_branch": "dev",
                "location": "under_registry",
            }
        ]
        self.scope_path = root / "scope.yaml"
        self.scope_path.write_text(yaml.safe_dump(scope), encoding="utf-8")
        self.watcher(watcher_pr(7, "MERGED", f"fix({TICKET}): the work"))
        self.exclude()
        for name, value in (
            ("OMNI_HOME", str(self.home)),
            ("ONEX_SKILL_OVERLAY_ROOTS", str(root / "no-settings-files")),
            ("OMNIMARKET_CLOSEOUT_SCOPE_OVERLAY", str(self.scope_path)),
            ("ONEX_PR_WATCHER_STATE", str(self.watcher_path)),
            ("ONEX_SPRINT_CLOSER_STATE_DIR", str(self.state_dir)),
            ("ONEX_TICKET_WRITE_ADMITTED_ASSIGNEES", closer_seam.OWNER),
        ):
            environment.setenv(name, value)
        for name in ("OMNIBASE_PATH", "ONEX_SETTINGS_STORE_KIND"):
            environment.delenv(name, raising=False)

    def watcher(self, *prs: dict[str, Any]) -> None:
        now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.watcher_path.write_text(
            json.dumps(
                {
                    "schema": 1,
                    "repos": {},
                    "prs": {str(i): pr for i, pr in enumerate(prs)},
                    "last_tick": now,
                    "last_full_resync": now,
                }
            ),
            encoding="utf-8",
        )

    def exclude(self, *ticket_ids: str) -> None:
        self.load_exclusions({"excluded_ticket_ids": list(ticket_ids)})

    def load_exclusions(self, document: dict[str, Any]) -> None:
        """Put ``document`` in the settings store as the exclusion record."""
        self._loads += 1
        asyncio.run(
            self.store.write_version(
                {
                    "overlay_id": EXCLUSION_SETTING,
                    "digest": str(self._loads),
                    "revision": self._loads,
                    "loaded_at": f"2026-12-20T00:00:{self._loads:02d}+00:00",
                    "document": document,
                }
            )
        )

    def store_verdict(self, **changed: int) -> None:
        (self.state_dir / VERDICT_FILE).write_text(
            json.dumps({TICKET: {**COUNTS, **changed}}), encoding="utf-8"
        )

    def sources(
        self, linear: Linear, *, dod: Dod | None = None
    ) -> LiveSprintCloserSources:
        build = getattr(runtime_sprint_closer, "live_sources", live_sources_from_env)
        built: LiveSprintCloserSources = build(self.home)
        node = HandlerLinearTicketWriteEffect(
            handler_factory=lambda _lane: HandlerCreateTicket(
                linear_client=cast(Any, linear),
                tracker=cast(Any, linear),
                state_resolver=_Resolver(),
            )
        )
        built.linear = closer_seam.linear_client(linear, self.state_dir, node=node)
        built.dod = cast(Any, dod or Dod(self.sha))
        built.integration_rows = lambda: ()
        closeout = getattr(built, "closeout", None)
        if closeout is not None:
            closeout.settings_store = self.store
            closeout.running.lab_pass = LabPass(self.sha)
        return built

    def run(self, linear: Linear, *, dod: Dod | None = None) -> ModelTicketOutcome:
        plan = ModelSprintCloserPlan(
            project_id="p",
            owner_assignees=(closer_seam.OWNER,),
            actor="test (none)",
            dry_run=False,
        )
        return self.sources(linear, dod=dod).run_ticket(plan, TICKET)


def work_record(ticket_id: str, runs: Sequence[str]) -> list[ModelWorkClaim]:
    """The author's claim before the merge and the claim of another session's reader, run ``run-reader``."""
    now = datetime.now(UTC)
    return [
        ModelWorkClaim(
            ticket_id=ticket_id,
            lane=lane,
            run=run,
            parent=parent,
            opened_at=now + timedelta(hours=hours),
        )
        for lane, run, parent, hours in (
            ("author-lane", "run-author", "session-a", -1),
            ("reader-lane", "run-reader", "session-b", 1),
        )
    ]


def declare_authorship(world: World, sources: LiveSprintCloserSources) -> None:
    """Every read of who authored, complete and naming nobody, and the reader's closing row showing it only read."""
    world.environment.setattr(
        sprint_closer_sources,
        "load_store_setting",
        lambda _id, model: model(authorship_read_max_age_s=86400),
    )

    def read(ask: ModelAuthorshipAsk) -> ModelAuthorshipRecord:
        ticket_id = ask.ticket_id
        merged, _ = sources._pr_facts(ticket_id, sources.pr_state())
        changes = merged_changes_of(
            ticket_id, merged, sources.closeout.home_root, sources.overlay
        )
        now = datetime.now(UTC)
        return ModelAuthorshipRecord(
            reads=tuple(
                ModelAuthorshipRead(
                    source=source,
                    ticket_id=ticket_id,
                    complete=True,
                    read_at=now,
                    revision=change_revision(changes or ()),
                )
                for source in EnumAuthorshipSource
            ),
            reading_only_runs=("run-reader",),
        )

    sources.authorship_record = read


def stored_rows(readings: Sequence[dict[str, Any]]) -> list[bytes]:
    """The publications of ``readings``, stored in the order of their ``read_at``."""
    return [
        json.dumps({"row": r, "stored_at": r["read_at"]}).encode("utf-8")
        for r in readings
    ]


def assert_done(outcome: ModelTicketOutcome, linear: Linear) -> None:
    assert "transition" in linear.writes, outcome.missing
    assert outcome.state_set == "Done", (outcome.missing, outcome.error)


def assert_held(outcome: ModelTicketOutcome, linear: Linear, *named: str) -> None:
    assert "transition" not in linear.writes, "Done was written for a held ticket"
    assert outcome.state_set is None
    text = "\n".join(outcome.missing)
    for name in named:
        assert name in text, text
