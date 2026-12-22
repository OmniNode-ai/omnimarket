# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed models of a host reading: a verdict read from one host's own state, at one moment.

A piece reading (``model_reading``) is a pure function of ledger rows in a closed window. A host
reading has no window: the state it reads exists only on the host and only now, so every run has
its own row key. The reading writer can take the rows as a source through its overlay.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.model_reading import EnumReadingOutcome, EnumReadingVerdict


class EnumHostProbe(StrEnum):
    LEDGER_OUTBOX = "ledger-outbox"
    LEDGER_OLD_NAMES = "ledger-old-names"
    #: Append one probe row through the bus and read it back from the durable store by a deadline.
    LEDGER_DURABILITY = "ledger-durability"
    HOST_CANARY = "host-canary"
    #: Join J1: the code graph's verdict for the nodes host discovery and placement depend on.
    JOIN_J1 = "join-j1"
    #: The declared copies of the lab host table agree on every field of every host (OMN-24558).
    HOST_TABLE_COPIES = "host-table-copies"
    #: The dev runtime's /ready body: boot wired count, parse counts per contract, time to ready (OMN-21592).
    RUNTIME_READY = "runtime-ready"
    #: The forwarder's workspace roots resolve from the host declaration with the environment variables unset (OMN-27791).
    FORWARDER_ROOTS = "forwarder-roots"


class EnumCanaryEnding(StrEnum):
    """How one host's canary lane ended (piece 2 of the base-first plan).

    ``typed``, ``busy`` and ``parked`` are typed endings: the lane started and ended with its result,
    or the placement refused it with its own typed refusal. ``parked`` is a refusal the host table
    or the load bar gives (the host is out of rotation, takes no unit of the canary's kind, or is
    over the bar): the host is listed as parked and never fails the reading. Every other ending is
    a failure of the host:
    a wrapper that was killed or a result that cannot be read is ``untyped``, a canary cut at its
    deadline is ``timed-out`` (never free capacity), a host the pool read could not reach is
    ``unreachable``, and a host the pool read admitted whose lane wrapper then refused to start for
    want of its installed lane guard copy is ``guard-missing`` (no lane can start there).
    """

    TYPED = "typed"
    BUSY = "busy"
    PARKED = "parked"
    UNTYPED = "untyped"
    TIMED_OUT = "timed-out"
    UNREACHABLE = "unreachable"
    GUARD_MISSING = "guard-missing"


class ModelCanaryHost(BaseModel):
    """One row of the lab host table as the canary reads it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1)
    pooled: bool
    #: Why the table parks the host; empty for a pooled host.
    reason: str = ""


class ModelCanaryRun(BaseModel):
    """What the route returned for one canary: exit code and output, or the deadline."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    exit_code: int | None
    stdout: str = ""
    stderr: str = ""
    timed_out: bool = False


class ModelCanaryHostReading(BaseModel):
    """One pooled host's canary: its ending, the disk it read and the slots the pool read gave."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    host: str = Field(min_length=1)
    ending: EnumCanaryEnding
    free_disk_gb: float | None = None
    #: The mount point ``free_disk_gb`` was read on; empty when the host gave none.
    free_disk_volume: str = ""
    slots: int | None = None
    #: The host's own load, available memory and hottest thermal zone as the canary read them;
    #: ``None`` when the host gave none (never zero).
    load1: float | None = None
    mem_avail_gb: float | None = None
    max_temp_c: float | None = None
    #: The placement's refusal as one token, for a host that ended busy or parked; else empty.
    refusal: str = ""
    #: Token-safe reasons this host fails the reading; empty when it passes.
    failures: tuple[str, ...] = ()

    @property
    def passed(self) -> bool:
        return not self.failures


class ModelProbeReading(BaseModel):
    """What one probe read: the verdict, why, and the measured cells for the row."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    probe: EnumHostProbe
    verdict: EnumReadingVerdict
    outcome: EnumReadingOutcome
    #: Token-safe reason codes, never blank.
    reasons: tuple[str, ...] = Field(min_length=1)
    cells: dict[str, str] = Field(default_factory=dict)


class ModelHostReadingCommand(BaseModel):
    """Read this host's declared probes now."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str = Field(min_length=1)
    #: Only these probes; empty means every probe the overlay declares for the host.
    probes: tuple[EnumHostProbe, ...] = ()
    #: A probe run reads and computes and appends nothing.
    write: bool = True


class ModelHostProbeOutcome(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    probe: EnumHostProbe
    host: str
    verdict: EnumReadingVerdict
    outcome: EnumReadingOutcome
    reasons: tuple[str, ...]
    #: The measured cells of the row (per-host endings for the host canary).
    cells: dict[str, str] = Field(default_factory=dict)
    row_key: str
    #: ``written``, ``already-written``, ``not-written`` (a probe) or ``append-failed:<why>``.
    ledger: str
    row: str | None = None

    @property
    def failed(self) -> bool:
        """The reading itself failed; a NOT_WORKING verdict that was read is not a failure."""
        return self.outcome is not EnumReadingOutcome.READ or self.ledger.startswith(
            "append-failed"
        )


class ModelHostReadingResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str
    status: Literal["completed", "failed"]
    host: str | None = None
    failure: str | None = None
    probes: tuple[ModelHostProbeOutcome, ...] = ()
