# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One pre-push hook's refusal: the hook id and the finding it printed.

``kind`` is ``memory`` when the hook was killed or its peak reached the lane memory cap, so a lane reads
"out of memory" and the measured ``peak_rss_bytes`` instead of a silent kill; ``finding`` otherwise."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict


class ModelPrepushRefusal(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    hook_id: str
    name: str = ""
    exit_code: int | None = None
    finding: str = ""
    kind: Literal["finding", "memory"] = "finding"
    peak_rss_bytes: int | None = None
