# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One pool host's capacity advertisement (OMN-20867).

The lab-work node publishes it on each pool host; the lab-fill planner reads it as
that host's headroom. Neither imports the other's models, so it lives here.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

#: One pseudo-tool ``disk-free:<bytes>:<mount>`` per drive in an advertisement (OMN-28970): the bytes free to the serve
#: user on the drive mounted there. It rides ``tools`` so a reader on an older omnimarket still parses the
#: advertisement. A host that advertises none is unread, never empty.
DISK_FREE_TOOL_PREFIX = "disk-free:"


class ModelHostCapacityAdvertisement(BaseModel):
    """One pool host's capacity at ``advertised_at``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    host_name: str
    cores: int = Field(..., ge=1)
    load1: float = Field(..., ge=0.0)
    mem_available_bytes: int = Field(..., ge=0)
    tools: list[str] = Field(default_factory=list)
    running_units: int = Field(default=0, ge=0)
    max_units: int = Field(default=1, ge=1)
    #: Added to load per core for RANKING only, never for the load bar: it keeps an
    #: evidence-lane host last-resort while idle hosts take the work (OMN-17485).
    rank_penalty: float = Field(default=0.0, ge=0.0)
    advertised_at: datetime
    cadence_seconds: int = Field(..., ge=1)
    #: The capacity inputs and verdict of OMN-23337, recorded on every reading. ``max_units`` is the computed slot
    #: cap when ``slot_cap_record`` names it; a non-empty ``capacity_refusal`` means the host takes no new unit.
    mem_total_bytes: int | None = Field(default=None, ge=1)
    swap_in_kb_s: float | None = Field(default=None, ge=0.0)
    swap_out_kb_s: float | None = Field(default=None, ge=0.0)
    #: Linux PSI ``some`` avg60 percent of CPU and I/O (OMN-24927); None when the host did not read them.
    cpu_psi_avg60: float | None = Field(default=None, ge=0.0)
    io_psi_avg60: float | None = Field(default=None, ge=0.0)
    slot_cap_record: str = ""
    capacity_refusal: str = ""

    @property
    def load_per_core(self) -> float:
        """Load per core, counting the units this host already runs."""
        return (self.load1 + self.running_units) / self.cores

    def describe(self) -> str:
        """One line for `onex lab-work hosts`."""
        return (
            f"{self.host_name}: load/core={self.load_per_core:.2f} (load1={self.load1:.1f}"
            f"+{self.running_units} running on {self.cores} cores) "
            f"free={self.mem_available_bytes / 1024**3:.1f}GB tools={','.join(self.tools)} "
            f"at {self.advertised_at:%H:%M:%SZ}"
        )
