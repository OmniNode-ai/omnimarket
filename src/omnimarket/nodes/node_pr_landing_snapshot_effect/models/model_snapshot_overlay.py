# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The landing snapshot step's deployment overlay: every setting, no code default for a deployment fact (OMN-23409)."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, model_validator

OVERLAY_ID = "node_pr_landing_snapshot_effect"
# The store name of the instance whose overlay file OVERLAY_FILE_ENV pins (the contract's overlay.pinned_id).
PINNED_OVERLAY_ID = "node_pr_landing_snapshot_effect_cutover"
# A second instance of the step (the cutover repositories' unit, OMN-23514) pins its own overlay file here;
# unset, the overlay is <root>/node_pr_landing_snapshot_effect/overlay.yaml under ONEX_SKILL_OVERLAY_ROOTS.
OVERLAY_FILE_ENV = "ONEX_LANDING_SNAPSHOT_OVERLAY_FILE"
_REDPANDA_FIELDS = (
    "facts_path",
    "watcher_state_path",
    "watcher_max_age_seconds",
    "owner",
    "record_journal",
    "emission_journal",
    "record_max_bytes",
)
_CONTROLLER_FIELDS = (
    "controller_facts_path",
    "controller_ticks_path",
    "controller_decisions_path",
    "controller_tail_bytes",
    "controller_max_age_seconds",
    "controller_sidecar_path",
    "external_blocker_kinds",
    "external_blocker_unbounded_kinds",
    "external_gate_hours",
)


class EnumSnapshotBackend(StrEnum):
    INMEMORY = "inmemory"
    REDPANDA = "redpanda"


class ModelSnapshotOverlay(BaseModel):
    """<root>/node_pr_landing_snapshot_effect/overlay.yaml."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    backend: EnumSnapshotBackend = Field(
        description="Where tick records go: kept in memory, or published on Redpanda."
    )
    record_topic: str = Field(
        min_length=1,
        description=(
            "The topic each tick's record is published on; the tick orchestrator's "
            "snapshot_topic reads it."
        ),
    )
    failed_topic: str = Field(
        min_length=1, description="The topic a typed snapshot failure is published on."
    )
    floor_piece: int = Field(
        ge=1,
        le=18,
        description="The floor piece the emission chains are counted under.",
    )
    bus_lane: str | None = Field(
        default=None,
        description=(
            "Redpanda only: the workspace bus lane records are published on (dev); the broker and "
            "client transport resolve from the lane config under workspace_root."
        ),
    )
    workspace_root: str | None = Field(
        default=None,
        description="Redpanda with bus_lane: the workspace root whose lane config names the broker.",
    )
    bootstrap_servers: str | None = Field(
        default=None,
        description="Redpanda only, in place of bus_lane: a plaintext lab broker started for a proof.",
    )
    facts_path: str | None = Field(
        default=None,
        description=(
            "Redpanda only: the landing controller's facts file for its last tick, the declared "
            "facts source until the node path ports the controller's Snapshot functions."
        ),
    )
    watcher_state_path: str | None = Field(
        default=None,
        description="Redpanda only: the PR watcher's state, the declared write-facts source.",
    )
    watcher_max_age_seconds: int | None = Field(
        default=None,
        ge=1,
        description="Redpanda only: a watcher state older than this is refused, never read.",
    )
    owner: str | None = Field(
        default=None,
        min_length=1,
        description="Redpanda only: the owner the watcher's repo#n keys are under.",
    )
    record_journal: str | None = Field(
        default=None,
        description="Redpanda only: the journal every tick's record is appended to.",
    )
    record_journal_max_records: int | None = Field(
        default=None,
        ge=1,
        description=(
            "Redpanda only: how many of the newest tick records the journal keeps (OMN-23757). The journal's one "
            "use is the already-recorded check, which needs the newest tick, and the broker holds every record "
            "(each is published before it is journaled), so a read parses only this many and an append that "
            "leaves more rewrites the file to this many. Absent, the journal is unbounded and each pass line "
            "names this key as missing."
        ),
    )
    emission_journal: str | None = Field(
        default=None,
        description="Redpanda only: the floor's emission journal each pass's chain is written to.",
    )
    record_max_bytes: int | None = Field(
        default=None,
        ge=1,
        description=(
            "Redpanda only: the largest tick record (its JSON, in bytes) the step publishes. The broker "
            "refuses a payload over its limit (1,048,588 bytes on the dev lane), so the overlay sets this "
            "below it; a record over it ends in the typed failed event record_too_large, never a "
            "refused publish."
        ),
    )
    pass_limit_seconds: int | None = Field(
        default=None,
        ge=1,
        description=(
            "How long one pass may run, counted from the start of the program (OMN-28101). A pass over it ends "
            "cycle_deadline_exceeded. Absent, the pass arms no limit of its own. The limit of whatever "
            "runs the program is only the outer bound for a run that never starts, so it sits above this plus the "
            "time a late start takes."
        ),
    )
    read_liveness: bool = Field(
        default=False,
        description="Read open PR heads using the declared liveness-reader overlay before recording the snapshot.",
    )
    merged_tree_clone_root: str | None = Field(
        default=None,
        description=(
            "OMN-27385: the directory holding one clone per repository (<root>/<repo>). When set, each open PR's "
            "merged-tree fact is read from its clone (five local git calls, no network) and the policy expects it, so "
            "a PR sharing an area with what merged since it branched is held until its merged tree passes."
        ),
    )
    controller_facts_path: str | None = Field(
        default=None,
        description=(
            "Cutover only: the landing controller's facts file, read with its tick and "
            "decision log and carried on the tick record (OMN-23665); set with its three "
            "companions, never alone."
        ),
    )
    controller_finished_facts_path: str | None = Field(
        default=None,
        description=(
            "Cutover only: the copy of the facts file the controller publishes when a tick has finished, after that "
            "tick's tick-log row (OMN-28101). When named, the carry reads this copy in place of "
            "controller_facts_path, finds the tick-log row of its tick wherever it sits in the tail, and never waits: "
            "an open tick does not hold the pass. A missing copy is an unread controller state. Set only with the "
            "controller carry fields."
        ),
    )
    controller_ticks_path: str | None = Field(
        default=None,
        description=(
            "Cutover only: the controller's tick log, one finished tick per line; its last "
            "row must be the facts file's tick (OMN-23665); set with its three companions, "
            "never alone."
        ),
    )
    controller_decisions_path: str | None = Field(
        default=None,
        description=(
            "Cutover only: the controller's decision log; a missing file is an empty log, "
            "and its rows for the facts file's tick ride on the carry (OMN-23665); set with "
            "its three companions, never alone."
        ),
    )
    controller_tail_bytes: int | None = Field(
        default=None,
        ge=1024,
        description=(
            "Cutover only: how many bytes from the end of the controller's tick log and of its decision log "
            "the pass may read (OMN-23708); the logs reach hundreds of megabytes, and only the newest finished "
            "tick and that tick's decisions are needed. A tail with no whole row, or one that does not reach "
            "back before the tick's decisions, is an unread controller state, never a partial one; set with "
            "its companions, never alone."
        ),
    )
    controller_max_age_seconds: int | None = Field(
        default=None,
        ge=1,
        description=(
            "Cutover only: a controller state older than this is refused (OMN-23665); set "
            "with its three companions, never alone."
        ),
    )

    controller_tick_open_wait_seconds: int | None = Field(
        default=75,
        ge=1,
        description=(
            "Cutover only: how long a pass that finds the controller's tick open (its facts written, its tick-log row "
            "not yet) reads again before it ends controller_tick_open (OMN-28101). An overlay that names none waits 75 s. The wait "
            "does not cover the open window: over 146 ticks read on the lab controller host on 2026-12-26 the time from the "
            "facts write to the tick-log row was 111 s at the median and 302 s at the 90th percentile, past the lab Job's "
            "110 s limit. Name controller_finished_facts_path to read a finished tick without waiting. Needs the poll interval."
        ),
    )
    controller_tick_open_poll_seconds: int | None = Field(
        default=5,
        ge=1,
        description="Cutover only: seconds between reads while waiting out an open controller tick (OMN-28101).",
    )
    controller_sidecar_path: str | None = Field(
        default=None,
        description=(
            "Cutover only: the controller's sidecar file; its external_judged (the external blockers a worker "
            "judged per pull request and head) is filled onto the pull requests' facts (OMN-22921); set with "
            "its companions, never alone. An unreadable file is an unread controller state, never an empty one."
        ),
    )
    external_blocker_kinds: tuple[str, ...] | None = Field(
        default=None,
        min_length=1,
        description=(
            "Cutover only: the blocker kinds that hold a pull request from a worker while the ref stands; "
            "filled into the facts' policy (OMN-22921)."
        ),
    )
    external_blocker_unbounded_kinds: tuple[str, ...] | None = Field(
        default=None,
        description="Cutover only: the kinds that hold with no time bound while the ref is open (OMN-22921).",
    )
    external_gate_hours: float | None = Field(
        default=None,
        gt=0,
        description="Cutover only: how long any other judged kind holds a pull request from a worker (OMN-22921).",
    )

    @model_validator(mode="after")
    def _redpanda_needs_its_fields(self) -> ModelSnapshotOverlay:
        if self.backend is EnumSnapshotBackend.REDPANDA:
            missing = [name for name in _REDPANDA_FIELDS if not getattr(self, name)]
            if missing:
                raise ValueError(f"the redpanda backend needs {', '.join(missing)}")
            if bool(self.bus_lane) == bool(self.bootstrap_servers):
                raise ValueError(
                    "the redpanda backend names one of bus_lane or bootstrap_servers"
                )
            if self.bus_lane and not self.workspace_root:
                raise ValueError("bus_lane needs workspace_root")
        return self

    @model_validator(mode="after")
    def _finished_copy_needs_the_controller_fields(self) -> ModelSnapshotOverlay:
        if self.controller_finished_facts_path and not self.controller_facts_path:
            raise ValueError(
                "controller_finished_facts_path needs the controller carry fields"
            )
        return self

    @model_validator(mode="after")
    def _tick_open_wait_needs_its_poll(self) -> ModelSnapshotOverlay:
        if bool(self.controller_tick_open_wait_seconds) != bool(
            self.controller_tick_open_poll_seconds
        ):
            raise ValueError(
                "controller_tick_open_wait_seconds and controller_tick_open_poll_seconds come together"
            )
        return self

    @model_validator(mode="after")
    def _controller_fields_come_as_a_set(self) -> ModelSnapshotOverlay:
        set_fields = [
            name
            for name in _CONTROLLER_FIELDS
            if getattr(self, name) is not None and getattr(self, name) != ""
        ]
        if set_fields and len(set_fields) != len(_CONTROLLER_FIELDS):
            missing = [name for name in _CONTROLLER_FIELDS if name not in set_fields]
            raise ValueError(
                f"the controller carry fields come as a set; set with "
                f"{', '.join(set_fields)}: {', '.join(missing)}"
            )
        return self


__all__: list[str] = [
    "OVERLAY_FILE_ENV",
    "OVERLAY_ID",
    "PINNED_OVERLAY_ID",
    "EnumSnapshotBackend",
    "ModelSnapshotOverlay",
]
