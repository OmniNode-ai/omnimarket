# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the landing pass's heal step reads of each open change, and the targets it picks from them (OMN-27684)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

_FROZEN = ConfigDict(extra="forbid", frozen=True)


class ModelHealChange(BaseModel):
    """One open pull request as the PR watcher last read it."""

    model_config = _FROZEN

    subject: str = Field(description="repo#n")
    head_sha: str
    head_ref: str
    base: str
    author: str
    title: str = ""
    draft: bool = True
    queued: bool = False
    merge_state: str = ""
    checks_sha: str = ""
    red_checks: int = 0
    total_checks: int = 0
    pending_checks: int = 0
    verdict: str = Field(default="", description="The watcher's CI verdict.")


class ModelPrLandingHealTargetsRequest(BaseModel):
    """The open changes, whose they may be, and what says which of them somebody works on or holds."""

    model_config = _FROZEN

    changes: tuple[ModelHealChange, ...]
    authors: tuple[str, ...] = Field(
        description="Our logins. A change of any other author is never healed."
    )
    repositories: tuple[str, ...]
    lane_rows: tuple[str, ...] = Field(
        description="Ledger CLAIM, STATUS and TERMINAL rows."
    )
    hold_rows: tuple[str, ...] = Field(description="Ledger HOLD and RELEASE rows.")
    claimed_prs: tuple[str, ...] = Field(
        description="Pull requests under a live claim of the PR claim registry."
    )
    leased: tuple[str, ...] = Field(
        description="Pull requests a landing worker holds a lease on."
    )
    never_lanes: tuple[str, ...] = Field(
        description="Lane name prefixes of sessions whose changes are never healed."
    )


class ModelPrLandingHealTargets(BaseModel):
    """The heal request's per-change fields; ``holds`` and ``leased`` targets are reported and never pushed to."""

    model_config = _FROZEN

    targets: dict[str, str] = Field(default_factory=dict)
    head_refs: dict[str, str] = Field(default_factory=dict)
    bases: dict[str, str] = Field(default_factory=dict)
    holds: dict[str, str] = Field(default_factory=dict)
    leased: tuple[str, ...] = ()
    skipped: dict[str, int] = Field(default_factory=dict)


class ModelHealPassSettings(BaseModel):
    """The contract's ``landing_pass_step`` block."""

    model_config = _FROZEN

    push: bool = Field(
        description="False: the pass runs in shadow beside the controller and pushes nothing."
    )
    tick_command: str
    tick_command_env: str
    state_directory: str
    controller_state_directory: str
    controller_state_env: str
    ledger_reader: str
    never_lanes: tuple[str, ...]


class ModelHealPassTickCommand(BaseModel):
    """What the step reads of the installed controller tick command: the environment the repair runs under."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    env_files: tuple[str, ...] = ()
    env: dict[str, str] = Field(default_factory=dict)


class ModelHealPassRecord(BaseModel):
    """One repair run: what it picked, what it passed over and each outcome row."""

    model_config = _FROZEN

    status: str = Field(
        description="ran, shadow, unread (nothing was pushed) or error."
    )
    at: str
    detail: str = ""
    targets: int = 0
    held: int = 0
    skipped: dict[str, int] = Field(default_factory=dict)
    rows: tuple[tuple[str, str, str], ...] = Field(
        default=(), description="(subject, outcome, detail) of each heal row."
    )


class ModelHealPassRequest(BaseModel):
    """One call of the landing pass's heal step, or of the repair run it starts. It travels on the bus, so it carries
    no environment: the process that serves it reads its own."""

    model_config = _FROZEN

    verb: Literal["heal-step", "heal-run"]
    tick: int = 0


class ModelHealPassAnswer(BaseModel):
    """What the call did; a step's ``record`` is the previous run's."""

    model_config = _FROZEN

    status: str = Field(description="started, running, not_run, or a run's status.")
    detail: str = ""
    record: ModelHealPassRecord | None = None
