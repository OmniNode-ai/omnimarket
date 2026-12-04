# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Why a local dashboard start failed, in the words a person reads (OMN-26620 AC37).

The server process says which fault it met on its output; the lifecycle that
started it, the CLI and the TUI say the same sentence for it. No sentence holds
an exception, an error number or a store path; the log they name holds those.
"""

from __future__ import annotations

from enum import StrEnum, unique
from typing import Final

#: Said while a start upgrades a store written by an earlier build (AC36).
UPDATING_LOCAL_DATA: Final = (
    "Updating your local data (first start after an update)\u2026"
)
#: Where the server's own error output goes, as shown to a person.
DASHBOARD_LOG_SHOWN: Final = "~/.onex/logs/dashboard.log"
#: How the server process says a fault to the lifecycle that started it.
DASHBOARD_FAULT_PREFIX: Final = "onex dashboard failed: "


@unique
class EnumDashboardStartFault(StrEnum):
    """One thing a dashboard start can trip on."""

    PAGES = "pages"
    PORT = "port"
    UPGRADE = "upgrade"
    UPGRADE_UNFINISHED = "upgrade_unfinished"
    STORE = "store"
    BUSY = "busy"
    SILENT = "silent"
    STOPPED = "stopped"

    @property
    def sentence(self) -> str:
        """What it tripped on, the fix, and where the details are."""
        return f"{_SENTENCES[self]} Details: {DASHBOARD_LOG_SHOWN}"


_SENTENCES: Final[dict[EnumDashboardStartFault, str]] = {
    EnumDashboardStartFault.PAGES: (
        "The dashboard pages could not be loaded. Reinstall onex, then start it again."
    ),
    EnumDashboardStartFault.PORT: (
        "The dashboard could not open its local port. Close what is using it, "
        "then start it again."
    ),
    EnumDashboardStartFault.UPGRADE: (
        "Your local data could not be updated. Close other onex windows, then "
        "start it again."
    ),
    EnumDashboardStartFault.UPGRADE_UNFINISHED: (
        "Your local data is still updating after 10 minutes. Close other onex "
        "windows, then start it again."
    ),
    EnumDashboardStartFault.STORE: (
        "Your local data could not be read. Close other onex windows, then try "
        "again; if it persists, run onex doctor."
    ),
    EnumDashboardStartFault.BUSY: (
        "Another dashboard start is running. Wait for it, then try again."
    ),
    EnumDashboardStartFault.SILENT: (
        "The dashboard started but did not answer. Run `onex dashboard stop`, "
        "then start it again."
    ),
    EnumDashboardStartFault.STOPPED: (
        "The dashboard stopped before it was ready. Start it again; if it "
        "repeats, run onex doctor."
    ),
}


#: Said when reading or stopping the dashboard failed on nothing named above.
DASHBOARD_ACTION_FAULTS: Final[dict[str, str]] = {
    "status": (
        f"The dashboard's state could not be read. Details: {DASHBOARD_LOG_SHOWN}"
    ),
    "stop": (
        f"The dashboard could not be stopped. Try again. Details: {DASHBOARD_LOG_SHOWN}"
    ),
}


def dashboard_sentences() -> frozenset[str]:
    """Every failure sentence the lifecycle says. They name the log, so a
    screen that withholds paths shows these as they are."""
    return frozenset(
        {fault.sentence for fault in EnumDashboardStartFault}
        | set(DASHBOARD_ACTION_FAULTS.values())
    )
