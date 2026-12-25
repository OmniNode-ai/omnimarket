# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What one host mirror tick is asked to do and what it did (OMN-25537)."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Final, cast

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.model_contract_section_layering import (
    lay_contract_section_under,
)

_DELIVERY = cast(
    "dict[str, float]",
    lay_contract_section_under("node_work_ledger_host_mirror_effect", "delivery", {}),
)
#: Below this much of the budget left, a resumed tick leaves the read to the next tick.
MIN_REREAD_SECONDS: Final[float] = float(_DELIVERY["min_reread_seconds"])


class EnumHostMirrorStatus(StrEnum):
    #: Every row the record held at the read is in the mirror.
    MIRRORED = "mirrored"
    #: The page bound ended the tick first; the next tick resumes from the watermark.
    PARTIAL = "partial"
    #: The read failed; the mirror and its state are as the tick found them.
    REFUSED = "refused"


class ModelHostMirrorRequest(BaseModel):
    """One tick: where the mirror and its state live and how the record is read."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    mirror_path: Path
    state_path: Path
    # The first tick reads this far back; later ticks resume from the watermark.
    window_seconds: int = Field(default=604800, gt=0)
    # A later tick asks for the rows that arrived since its last complete read began, less this: it covers a
    # row committed out of order and the clock difference between this host and the database.
    overlap_seconds: int = Field(default=600, ge=0)
    # The read node refuses an answer over about 900 KB; 200 rows of about 2 KB each stay well under it.
    page_size: int = Field(default=200, ge=1, le=5000)
    # Ten pages of about 5 s each, for two files, fit the tick's 100 s run limit; a longer backfill resumes on the next tick.
    max_pages: int = Field(default=10, ge=1)
    # How many timed-out reads a tick with no watermark asks again, in all. Two cover about 200 s with the read command's
    # 60 s bound, past the 96 s the ledger reader was without a ready pod on 2026-12-22, and end inside the fill pod's
    # 590 s deadline.
    timeout_rereads: int = Field(default=2, ge=0)
    # Unit run limit is 100 s; start allowance 10 s.
    resume_reread_budget_seconds: float = Field(
        default=float(_DELIVERY["resume_reread_budget_seconds"]), ge=0
    )
    now: datetime | None = None


class ModelHostMirrorResult(BaseModel):
    """What the tick did, and the lag of the mirror behind the record at the read."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    status: EnumHostMirrorStatus
    rows_appended: int = Field(ge=0)
    pages: int = Field(ge=0)
    mirror_path: str
    mirror_newest_row_ts: datetime | None = None
    record_newest_row_ts: datetime | None = None
    # Seconds the mirror's newest row stamp trails the record's, at the read; None when either is unknown.
    lag_seconds: int | None = None
    reset: bool = False
    detail: str = ""
