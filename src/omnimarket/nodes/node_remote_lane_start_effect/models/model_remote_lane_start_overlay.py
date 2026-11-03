# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ``remote_lane_start`` overlay as the start effect reads it.

Every key is required: a key no overlay supplies refuses naming the key. The orchestrator
reads the same overlay document through its own model; each model ignores the other's keys.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

OVERLAY_ID = "remote_lane_start"


class ModelRemoteLaneStartEffectOverlay(BaseModel):
    """``remote_lane_start.*`` keys the start effect reads."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    # The argv that runs one shell command on a remote host; {target} and {command} are placeholders.
    ssh_argv: tuple[str, ...] = Field(min_length=1)
    # The argv prefix that runs one shell command on the launching host itself; the command is appended.
    local_argv: tuple[str, ...] = Field(min_length=1)
    # The argv prefix that runs the command that follows it in a session of its own (setsid, or a wrapper where there is none).
    detach_argv: tuple[str, ...] = Field(min_length=1)
    # Where a host's registry root may be, per host; {home} is the remote user's home.
    home_candidates: tuple[str, ...] = Field(min_length=1)
    # The engine's argv with {model}, {brief_path} and {workdir} placeholders.
    engine_argv: tuple[str, ...] = Field(min_length=1)
    # Where the detached engine's log and exit file live on the host; {run_id} is the lane's run id.
    run_dir: str = Field(min_length=1)
    start_timeout_seconds: float = Field(gt=0)
    prepare_timeout_seconds: float = Field(gt=0)
    stop_grace_seconds: float = Field(gt=0)
    receipt_dir: str = Field(min_length=1)
