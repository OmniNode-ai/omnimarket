# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The models of node_host_drift_owner_dispatch_effect (OMN-24239).

The request says only whether the pass places lanes. Everything else comes from the host drift checker's
state file (the open items), the overlay (bounds, actor, dispatch settings) and the ledger (the lanes
already live). The result names every lane the pass placed or would place and every cause it skipped.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from omnimarket.models.model_drift_open_item import (
    ModelDriftOpenItem,
    ModelDriftState,
)
from omnimarket.models.model_stall_cause import (
    ModelCauseSkip,
    ModelRowRefusal,
)


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ModelDriftOwnerRequest(_Frozen):
    """One pass. A dry run starts no lane and records no dispatch."""

    dry_run: bool


class ModelLaneEnd(_Frozen):
    """What the ledger shows of the lane the dispatch record names for a cause (OMN-24239)."""

    lane: str
    claimed: bool
    #: The ``outcome=`` cell of its newest TERMINAL row; empty while it has none.
    outcome: str = ""
    #: That TERMINAL row's text.
    terminal: str = ""
    #: That TERMINAL row's ``blocker=`` cell; empty when it has none.
    blocker: str = ""


class ModelLiveLanes(_Frozen):
    """The lanes the ledger shows live for the cause keys asked about."""

    covered_causes: tuple[str, ...]
    covered_lanes: tuple[str, ...]
    #: Cause key -> the blocker text of the newest lane for that cause that stopped (a blocked TERMINAL), OMN-27384.
    stopped_blockers: dict[str, str] = {}
    #: Cause keys whose lane read timed out or had no time (OMN-27916): neither covered nor free, held back this pass.
    unread_causes: tuple[str, ...] = ()
    #: Cause key -> the state of the recorded lane asked about.
    lane_ends: dict[str, ModelLaneEnd] = {}


class ModelPlaceOutcome(_Frozen):
    """What the lane runner answered for one placement."""

    started: bool
    detail: str
    #: The runner's exit code when it refused; None when it started or did not run.
    exit_code: int | None = None
    #: True when the runner stored the lane on its own queue.
    queued: bool = False


class ModelBriefPrepared(_Frozen):
    """What building and checking one lane brief answered: the written path, the verdict and the bytes checked."""

    path: str
    #: True only when the lane-brief check passed on the bytes at ``path``; the check leaves the stamp the runner reads.
    passed: bool
    #: The sha256 of the bytes the check read (the runner's stamp is keyed by it); empty when no brief was written.
    sha256: str
    #: The check's own refusal reasons when ``passed`` is false; empty when it passed.
    detail: str
    #: True when the pass's remaining time ran out before the brief was checked: the brief neither passed nor was
    #: refused, the next pass prepares it again (OMN-24239).
    deferred: bool = False


class ModelSilentHost(_Frozen):
    """A required host the fleet record shows silent: its heartbeat is stale or was never received (OMN-27878)."""

    host: str
    role: str
    #: The newest heartbeat's UTC stamp; empty when none was ever received.
    last_heartbeat_at: str
    #: The manifest's heartbeat bound, the age past which a heartbeat is stale.
    stale_after_seconds: int


class ModelSilentHostRead(_Frozen):
    """The silent required hosts of one read of the fleet record; ``unread`` names why the record is no evidence."""

    silent: tuple[ModelSilentHost, ...] = ()
    unread: str = ""


class ModelDriftLanePlaced(_Frozen):
    """One lane the pass placed (started) or would place (dry run), or failed to place."""

    cause_key: str
    lane: str
    argv: tuple[str, ...]
    brief_path: str
    #: True when the lane-brief check passed on this lane's brief; a lane whose brief failed it is never handed to the runner.
    brief_checked: bool
    brief_sha256: str
    started: bool
    dry_run: bool
    detail: str
    #: True when the pass's time budget ended before this lane's brief was checked; nothing was refused, nothing is
    #: recorded, and the next pass places it (OMN-24239).
    deferred: bool = False


class ModelDriftParked(_Frozen):
    """A cause parked on a missing OPERATOR-CONSENT: no lane is dispatched, one message names the blocker's names (OMN-27384)."""

    cause_key: str
    names: tuple[str, ...]


class ModelDriftOwnerResult(_Frozen):
    """The pass: items read, rows rendered, lanes placed, causes skipped, rows refused."""

    host: str
    items_read: int
    rows_rendered: int
    lanes: tuple[ModelDriftLanePlaced, ...]
    skipped: tuple[ModelCauseSkip, ...]
    refusals: tuple[ModelRowRefusal, ...]
    parked: tuple[ModelDriftParked, ...] = ()
    #: Why this pass could not judge host silence from the fleet record; empty when it did or the reading is off.
    silent_unread: str = ""


__all__ = [
    "ModelBriefPrepared",
    "ModelDriftLanePlaced",
    "ModelDriftOpenItem",
    "ModelDriftOwnerRequest",
    "ModelDriftOwnerResult",
    "ModelDriftParked",
    "ModelDriftState",
    "ModelLaneEnd",
    "ModelLiveLanes",
    "ModelPlaceOutcome",
    "ModelSilentHost",
    "ModelSilentHostRead",
]
