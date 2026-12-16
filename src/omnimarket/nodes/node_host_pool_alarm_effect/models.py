"""Typed input and output of the throughput tick's host pool alarm (OMN-17427).

Frozen dataclasses, not pydantic: throughput_tick.py, which calls the handler, runs in the offline skill suites and on
installed plugin copies, where only the standard library is installed.
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from omnimarket.models.model_host_pool_reading import ModelHostPoolReading

# The bounds are the tick's own. Swap-in over 20 MB/s is a host paging its working set back in (one pool host read
# 85 MB/s while it answered the probe in 20 s); the admission bar now refuses swap-in over the same bound
# (ADMIT_MAX_SWAP_IN_KB_S, OMN-21288). Memory PSI is judged far above the admission bar (5), which only refuses placement and prints as a NOTE; the
# macOS critical level is the admission bar's own.
SWAP_IN_BOUND_KB_S = 20000.0
MEM_PSI_BOUND = 20.0
MEM_PRESSURE_CRITICAL = 4
# Swap-in counts as paging only with memory pressure behind it: swap in use, or memory PSI over a low floor. The five
# recorded rows of 2026-11-20 read swap 29 to 31 percent and mempsi 0.31 to 5.68 (OMN-27075).
SWAP_USED_PRESSURE_FLOOR = 0.10
MEM_PSI_PRESSURE_FLOOR = 0.25
# A paging host that has not read clean twice within this window is the one case no code resolves: one decision row
# (OMN-27121). Inside it the host's slots are held and its memory holders are drained by their declared release path.
ESCALATE_AFTER = timedelta(minutes=120)
# The release path declared for each holder kind the pool read can name. A lane worker is left to finish (the held
# slots stop new ones) and an unowned process is never touched.
RELEASE_PATHS = {"lab-stack": "node_lab_stack_reaper_effect"}


@dataclass(frozen=True)
class ModelHostPoolAlarmRequest:
    """The pool read of this tick, where the per-host streaks are kept, and where the attention rows go."""

    readings: list[ModelHostPoolReading]
    now: datetime
    state_dir: Path  # holds host-pool-alarm.json, the consecutive reads of each host
    exception_dir: Path | None = None  # the exception queue; None: its default
    emit: bool = (
        True  # False (a read-only tick): nothing is written, the streaks are only read
    )
    runner: Path | None = None  # the exception queue's mechanize runner
    parent: str | None = None
    plugin_repo: str | None = (
        None  # the repository the exception rows are filed against (the repos overlay's plugin_source)
    )


@dataclass(frozen=True)
class ModelHostDrain:
    """One memory holder of a paging host and the declared node that releases it (the tick runs that node)."""

    host: str
    holder: str
    path: str
    rss_mb: float


@dataclass(frozen=True)
class ModelHostPoolAlarm:
    """The findings as (level, loop, why, fix), the hosts whose free-headroom line the tick must not act on, and the
    drains it asks for (each once per episode)."""

    found: list[tuple[str, str, str, str]]
    silenced: frozenset[str]
    drains: list[ModelHostDrain] = field(default_factory=list)
