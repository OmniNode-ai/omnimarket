# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The host-local lane closeout sweep's settings, all of them an overlay's (OMN-23375)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ModelLaneCloseoutSweepSettings(BaseModel):
    """Where a lab host keeps its lane run directories and worktrees, and when a lane counts as ended.

    The overlay ``node_lane_closeout_sweep_effect`` supplies every field; the node holds no default.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    runs_root: str = Field(
        description="Directory holding each launched lane's run directory and its .ctx context directory."
    )
    extra_runs_roots: tuple[str, ...] = Field(
        default=(),
        description="More run roots the sweep scans beside runs_root, for a host whose runner writes lane run directories to more than one root (a launcher's work root on another volume). Each root is read and closed out the same way.",
    )
    worktrees_dir: str = Field(
        description="Directory under the registry root holding one directory per lane."
    )
    records_dir: str = Field(
        description="Directory under the state directory where one closeout record per lane run is written."
    )
    ctx_suffix: str = Field(
        description="Suffix of a lane run's context directory name."
    )
    run_prefixes: tuple[str, ...] = Field(
        description="Prefixes a launcher puts before the lane name in its run directory name."
    )
    finished_markers: tuple[str, ...] = Field(
        description="Files whose presence in a context directory says the engine ended."
    )
    grace_seconds: int = Field(
        ge=0,
        description="How long after the engine ended the launcher may still read the run directory.",
    )
    orphan_age_seconds: int = Field(
        ge=0,
        description="Age at which a context directory with no end marker and no live process, or a lane directory with no context, counts as ended.",
    )
    max_lanes_per_sweep: int = Field(
        ge=1,
        description="Ended lane runs closed out in one sweep; the rest wait for the next tick.",
    )
    tick_budget_seconds: int = Field(
        ge=1,
        description="Seconds after a sweep starts at which it stops starting new lane closeouts; the rest wait for the next tick. Set under the unit's run limit.",
    )
    salvage_branch_prefix: str = Field(
        description="A dirty tree is committed to <prefix>/<tag> and pushed before it is removed."
    )
    saved_dir: str | None = Field(
        default=None,
        description="Absolute folder on this host the unsaved work of a lane's folders is saved into before removal; never inside a run root or the worktrees folder. None removes nothing.",
    )
    throwaway_names: tuple[str, ...] | None = Field(
        default=None,
        description="Shell patterns of one path part (environments, caches, bytecode) whose untracked content is neither saved nor kept. None removes nothing.",
    )
    secret_names: tuple[str, ...] | None = Field(
        default=None,
        description="Shell patterns of one path part that can hold a secret; such a file is never copied. None removes nothing.",
    )
    secret_action: Literal["remove", "keep"] | None = Field(
        default=None,
        description="What a folder with a secret-named file gets: remove it uncopied with the folder, or keep the folder. None removes nothing.",
    )
    outbox_names: tuple[str, ...] | None = Field(
        default=None,
        description="Shell patterns of a ledger outbox file name; one that holds a row keeps its folder. None removes nothing.",
    )
    save_max_bytes: int | None = Field(
        default=None,
        ge=1,
        description="Unsaved work larger than this many bytes is not copied and its folder stays. None removes nothing.",
    )
    end_records_dir: str | None = Field(
        default=None,
        description="Absolute directory the lane guard writes its end records into (the guard overlay's record_dir); None reads no end records.",
    )
    receipts_root: str = Field(
        default="~/.local/state/omni/remote-lanes",
        description="Directory holding one directory per lane, each with the remote-lane receipts the sweep ends when their runner died.",
    )
    receipt_min_age_seconds: int = Field(
        default=600,
        ge=0,
        description="A receipt younger than this is never ended: its runner may still be starting.",
    )
