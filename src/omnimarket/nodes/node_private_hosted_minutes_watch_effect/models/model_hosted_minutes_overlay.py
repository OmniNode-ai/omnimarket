# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The deployment values of the watch: included minutes, the alert fraction and the alert target."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelHostedMinutesOverlay(BaseModel):
    """Read from the node overlay; neither field has a default."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    included_minutes: int = Field(gt=0)
    alert_fraction: float = Field(gt=0, le=1)
    # The alert target: the operator host's alert-channel library and the env file it sources. Neither is a secret (paths only); with
    # no library the alert is not sent and the run reports "unconfigured".
    alert_channel_lib: str | None = Field(default=None, min_length=1)
    alert_channel_env_file: str | None = Field(default=None, min_length=1)
