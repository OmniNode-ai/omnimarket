# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Ask the closeout decision node before a Done, with facts read live (OMN-28273).

The rules are ``node_dod_closeout_sweep_compute``'s and none is repeated here: this module reads what that node's
flip decision takes, the way ``node_ticket_closer_scheduled_effect`` asks it, and hands an unread source over as
unread. The node and the scheduled closer's verifier receipt are handed in by ``runtime_sprint_closer``; without
them nothing answers and no ticket is set Done. Two facts have their one stored source here:

* the exclusion list is the ``sprint_closer_exclusions`` record of the settings store, read from the store the
  process declares, else from the copy the host keeps of it;
* the verdict a Done rested on is ``closer-done-verdicts.json`` in the closer's state directory, written before
  the Done is sent and put back when the ticket does not read Done.
"""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from functools import partial
from importlib import resources
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, cast

import yaml
from pydantic import BaseModel

from omnimarket.handlers.overlay_store.customer_path_settings import (
    declared_store_from_inputs,
    load_store_setting,
)
from omnimarket.handlers.overlay_store.overlay_errors import (
    NodeOverlayError,
    NodeOverlayNotFoundError,
)
from omnimarket.handlers.overlay_store.snapshot_document import (
    StoreSnapshotUnusableError,
    read_fresh_snapshot_overlay,
)
from omnimarket.models.closeout_scope_overlay import (
    EnumRunningReceiptSource,
    ModelCloseoutScopeOverlay,
)
from omnimarket.models.closer_guard_facts import ModelCloserVerdictCounts
from omnimarket.models.dod_closeout_sweep import (
    EnumCloseoutAction,
    EnumCloseoutDecisionKind,
    ModelDodCloseoutDecisionRequest,
    ModelDodCloseoutDecisionResult,
)
from omnimarket.models.model_dod_verify_state import ModelDodVerifyState
from omnimarket.models.model_ticket_io import ModelCreateTicketResult
from omnimarket.models.runtime_proof.model_runtime_proof_close import (
    ModelProofCloseRequest,
)
from omnimarket.models.ticket_closer import (
    ModelCloserCandidate,
    ModelCloserVerifyReading,
)
from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_by_pr_rules import (
    open_prs,
)
from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_carried_rules import (
    guard_facts_from_read,
)
from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_pr_rules import (
    pr_states,
)
from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_pr_sources import (
    GitCloneMergeSubjects,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_repository_merges import (
    RepositoryMergeReader,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_running_proof import (
    RunningBuildReader,
    repository_holds,
)
from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
    ModelCloseoutRuling,
    ModelSprintCloserExclusions,
    ModelSprintCloserLimits,
)
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.contract_candidate_source import (
    ProtocolCloserRuntimeReceipts,
)
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.dod_verify_reading import (
    reading_from_state,
)

if TYPE_CHECKING:
    from omnibase_spi.protocols.storage import ProtocolOverlayStore

EXCLUSION_SETTING_ID = "sprint_closer_exclusions"
LIMITS_SETTING_ID = "node_sprint_closer_effect"
_LIMIT_KEYS = ", ".join(ModelSprintCloserLimits.model_fields)
VERDICT_FILE = "closer-done-verdicts.json"
_HELD = "closeout decision"

# The scheduled closer's addition of a clean verifier pass to a proof request's runtime receipts.
VerifierReceipt = Callable[
    [ModelCloserCandidate, ModelCloserVerifyReading], ModelProofCloseRequest | None
]


class ProtocolCloseoutNode(Protocol):
    """``node_dod_closeout_sweep_compute``'s entry, asked for one flip decision."""

    def handle(
        self, request: ModelDodCloseoutDecisionRequest
    ) -> ModelDodCloseoutDecisionResult: ...


def write_state(path: Path, data: Mapping[str, object]) -> None:
    """Replace the file in one step, so a concurrent reader never sees half of it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp")
    tmp.write_text(json.dumps(data, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


def _store_snapshot_root() -> str:
    """The folder of the host's store copies, as this node's contract declares it."""
    text = (
        resources.files("omnimarket.nodes.node_sprint_closer_effect")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    return str(yaml.safe_load(text)["sprint_closer"]["store_snapshot_root"])


def read_stored[ModelT: BaseModel](
    overlay_id: str,
    model: type[ModelT],
    from_store: Callable[..., ModelT],
    store: ProtocolOverlayStore | None = None,
    *,
    now: datetime | None = None,
    environ: Mapping[str, str] | None = None,
) -> ModelT | None:
    """One stored record of the closer, or None when it cannot be read.

    The store handed in, else the one the process declares, is the only source when there is one: a store that does
    not answer or holds no record is unread. With no store, the host's copy, refreshed within its keep-list bound.
    ``from_store`` is the caller's ``load_store_setting``, bound to the record it reads, so each record's name stands
    at its reader.
    """
    try:
        chosen = store
        if chosen is None:
            chosen = declared_store_from_inputs(overlay_id, environ)
        if chosen is not None:
            return from_store(store=chosen)
        return read_fresh_snapshot_overlay(
            overlay_id,
            model,
            _store_snapshot_root(),
            now=datetime.now(UTC) if now is None else now,
        )
    except (NodeOverlayError, StoreSnapshotUnusableError):
        return None


def read_exclusions(
    store: ProtocolOverlayStore | None,
    *,
    now: datetime | None = None,
    environ: Mapping[str, str] | None = None,
) -> tuple[str, ...] | None:
    """The exclusion list, or None when it cannot be read (:func:`read_stored`)."""
    held = read_stored(
        EXCLUSION_SETTING_ID,
        ModelSprintCloserExclusions,
        partial(load_store_setting, EXCLUSION_SETTING_ID, ModelSprintCloserExclusions),
        store,
        now=now,
        environ=environ,
    )
    return None if held is None else held.excluded_ticket_ids


def read_ticket_read_limits(
    store: ProtocolOverlayStore | None = None,
    *,
    now: datetime | None = None,
    environ: Mapping[str, str] | None = None,
) -> ModelSprintCloserLimits:
    """The stored time limits of a ticket read; a value that cannot be read refuses and names the keys.

    Read the way the exclusion list is read. No file and no code holds a value.
    """
    needs = f"the run needs {_LIMIT_KEYS} of the {LIMITS_SETTING_ID} record"
    try:
        chosen = store
        if chosen is None:
            chosen = declared_store_from_inputs(LIMITS_SETTING_ID, environ)
        if chosen is not None:
            return load_store_setting(
                LIMITS_SETTING_ID, ModelSprintCloserLimits, store=chosen
            )
        held = read_fresh_snapshot_overlay(
            LIMITS_SETTING_ID,
            ModelSprintCloserLimits,
            _store_snapshot_root(),
            now=datetime.now(UTC) if now is None else now,
        )
    except (NodeOverlayError, StoreSnapshotUnusableError) as exc:
        raise NodeOverlayError(
            f"{needs}: {exc}", overlay_id=LIMITS_SETTING_ID
        ) from None
    if held is None:
        raise NodeOverlayNotFoundError(
            f"{needs}: no store is declared and the host holds no copy of it",
            overlay_id=LIMITS_SETTING_ID,
        )
    return held


class DoneVerdictStore:
    """The verifier counters each of the closer's Done writes rested on, by ticket."""

    def __init__(self, state_dir: Path) -> None:
        self.state_dir = state_dir
        self._lock = threading.Lock()

    def _entries(self) -> dict[str, object]:
        path = self.state_dir / VERDICT_FILE
        if not path.exists():
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError(f"{VERDICT_FILE} holds no object")
        return cast(dict[str, object], data)

    def read(self, ticket_id: str) -> ModelCloserVerdictCounts | None:
        """The stored counters, None when the ticket has none. Raises OSError or ValueError when unreadable."""
        entry = self._entries().get(ticket_id)
        return None if entry is None else ModelCloserVerdictCounts.model_validate(entry)

    def put(self, ticket_id: str, verdict: ModelCloserVerdictCounts | None) -> None:
        with self._lock:
            entries = self._entries()
            if verdict is None:
                entries.pop(ticket_id, None)
            else:
                entries[ticket_id] = verdict.model_dump(mode="json")
            write_state(self.state_dir / VERDICT_FILE, entries)


class ProtocolCloseoutDecision(Protocol):
    def ask(
        self,
        *,
        ticket_id: str,
        read: ModelCreateTicketResult | None,
        criteria: tuple[str, ...],
        watcher: Mapping[str, object] | None,
        dod_state: Mapping[str, object] | None,
        answered: tuple[str, ...] = (),
    ) -> ModelCloseoutRuling: ...

    def record(
        self, ticket_id: str, verdict: ModelCloserVerdictCounts | None
    ) -> ModelCloserVerdictCounts | None: ...


class CloseoutDecision:
    """One ticket's facts, read now, and the decision node's answer on them."""

    def __init__(
        self,
        *,
        node: ProtocolCloseoutNode,
        verifier_receipt: VerifierReceipt,
        home_root: Path,
        overlay: ModelCloseoutScopeOverlay,
        verdicts: DoneVerdictStore,
        receipts: ProtocolCloserRuntimeReceipts | None,
        settings_store: ProtocolOverlayStore | None = None,
        image_labels: Callable[[], Mapping[str, str] | None] | None = None,
        plugin_record: Path | None = None,
    ) -> None:
        self._node = node
        self._verifier_receipt = verifier_receipt
        self.home_root = home_root
        self._overlay = overlay
        self.verdicts = verdicts
        # What the build running now records, per repository (OMN-28339).
        self.running = RunningBuildReader(
            home_root,
            overlay,
            lab_pass=receipts,
            image_labels=image_labels,
            plugin_record=plugin_record,
        )
        # None: the store the process's own inputs declare, built at each read, else the host's copy.
        self.settings_store = settings_store

    def record(
        self, ticket_id: str, verdict: ModelCloserVerdictCounts | None
    ) -> ModelCloserVerdictCounts | None:
        """Store ``verdict`` as the one the ticket's Done rests on; returns what was stored before."""
        previous = self.verdicts.read(ticket_id)
        self.verdicts.put(ticket_id, verdict)
        return previous

    def ask(
        self,
        *,
        ticket_id: str,
        read: ModelCreateTicketResult | None,
        criteria: tuple[str, ...],
        watcher: Mapping[str, object] | None,
        dod_state: Mapping[str, object] | None,
        answered: tuple[str, ...] = (),
    ) -> ModelCloseoutRuling:
        """May the ticket close? A failure to reach an answer is a hold that names itself.

        ``answered`` names the requirements a lab reading answers; the node counts them beside those a check binds.
        """
        try:
            return self._ask(ticket_id, read, criteria, watcher, dod_state, answered)
        except Exception as exc:
            return ModelCloseoutRuling(
                may_close=False,
                missing=(f"{_HELD}: not reached: {type(exc).__name__}",),
            )

    def _merges(self, ticket_id: str) -> tuple[dict[str, tuple[str, str]], list[str]]:
        """Each repository's newest (clone, sha) merge naming the ticket, newest first,
        and the repositories whose merges were not read."""
        reader = RepositoryMergeReader(self.home_root, self._overlay)
        found = reader.merges_by_repository(ticket_id)
        return found, list(reader.unread_repositories)

    def _ask(
        self,
        ticket_id: str,
        read: ModelCreateTicketResult | None,
        criteria: tuple[str, ...],
        watcher: Mapping[str, object] | None,
        dod_state: Mapping[str, object] | None,
        answered: tuple[str, ...],
    ) -> ModelCloseoutRuling:
        unread: list[str] = []
        stored_read = True
        reopened: ModelCloserVerdictCounts | None = None
        try:
            reopened = self.verdicts.read(ticket_id)
        except (OSError, ValueError):
            stored_read = False
            unread.append("the closer's stored verdicts were not read")
        if read is None:
            unread.append("the ticket's facts were not read")
        if watcher is None:
            unread.append("the PR watcher state was not read")

        reading: ModelCloserVerifyReading | None = None
        if dod_state is None:
            unread.append("the dod_verify counters were not read")
        else:
            reading = reading_from_state(
                ticket_id, ModelDodVerifyState.model_validate(dict(dod_state))
            )
            if not reading.ran:
                unread.append(f"dod_verify judged nothing: {reading.error_code}")
                reading = None
        counts = (
            None
            if reading is None
            else ModelCloserVerdictCounts(
                total_checks=reading.total_checks,
                verified_count=reading.verified_count,
                failed_count=reading.failed_count,
                non_probative_count=reading.non_probative_count,
                behavior_proving_count=reading.behavior_proving_count,
            )
        )

        merges, unread_repositories = self._merges(ticket_id)
        # The decision node is asked about the newest merge of a repository that runs something.
        excused = {
            r.name
            for r in self._overlay.pr_repositories
            if r.running_receipt is EnumRunningReceiptSource.EXCUSED
        }
        merge = next(
            (found for name, found in merges.items() if name not in excused),
            next(iter(merges.values()), None),
        )
        if unread_repositories:
            unread.append(
                f"the merges of {', '.join(unread_repositories)} were not read"
            )
        all_merged: bool | None = None
        if watcher is not None and not unread_repositories:
            pending = open_prs(watcher, self._overlay).get(ticket_id)
            all_merged = merge is not None and not pending

        running = self.running.read()
        unproven = repository_holds(merges, self._overlay, running)
        proof: ModelProofCloseRequest | None = None
        if merge is not None and not unread_repositories:
            clone, sha = merge
            proof = ModelProofCloseRequest(
                ticket_id=ticket_id,
                change_merged=True,
                change_sha=sha,
                repo_path=clone,
                receipts=running.receipts,
            )
            if reading is not None:
                proof = self._verifier_receipt(
                    ModelCloserCandidate(
                        ticket_id=ticket_id,
                        criteria=criteria,
                        all_prs_merged=bool(all_merged),
                        runtime_proof=proof,
                    ),
                    reading,
                )

        subjects = GitCloneMergeSubjects(self.home_root, self._overlay).subjects()
        excluded = read_exclusions(self.settings_store)
        guard_facts = (
            None
            if read is None
            else guard_facts_from_read(
                read,
                excluded_ticket_ids=excluded,
                pull_requests=pr_states(watcher, subjects),
                reopened_verdict=reopened,
            )
        )
        request = ModelDodCloseoutDecisionRequest(
            kind=EnumCloseoutDecisionKind.FLIP_DECISION,
            date=datetime.now(UTC).date().isoformat(),
            ticket_id=ticket_id,
            total_checks=0 if counts is None else counts.total_checks,
            verified_count=0 if counts is None else counts.verified_count,
            failed_count=0 if counts is None else counts.failed_count,
            non_probative_count=0 if counts is None else counts.non_probative_count,
            behavior_proving_count=0
            if counts is None
            else counts.behavior_proving_count,
            criteria=list(criteria),
            bound_criteria=[]
            if reading is None
            else sorted({*reading.bound_criteria, *answered}),
            # The node's request refuses None here: an unread merge state is sent as not merged, which holds, and
            # ``unread`` names it.
            all_prs_merged=bool(all_merged),
            runtime_proof=proof,
            guard_facts=guard_facts,
        )
        answer = self._node.handle(request)
        if answer is None:
            return ModelCloseoutRuling(
                may_close=False,
                missing=(
                    f"{_HELD}: no answer from node_dod_closeout_sweep_compute",
                    *(f"not read: {u}" for u in unread),
                ),
            )
        if (
            answer.action is EnumCloseoutAction.FLIPPED_DONE
            and stored_read
            and not unproven
            and not unread_repositories
        ):
            return ModelCloseoutRuling(may_close=True, verdict=counts)
        missing: list[str] = []
        if answer.unmet:
            why = f" ({answer.reason})" if answer.reason else ""
            missing.append(f"{_HELD} holds: {', '.join(answer.unmet)}{why}")
        missing.extend(f"{_HELD} holds: {line}" for line in unproven)
        missing.extend(f"not read: {u}" for u in unread)
        return ModelCloseoutRuling(
            may_close=False,
            missing=tuple(missing) or (f"{_HELD} holds: {answer.action}",),
        )
