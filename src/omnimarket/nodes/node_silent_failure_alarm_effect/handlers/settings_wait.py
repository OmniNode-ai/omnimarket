# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The settings store's writer left a request waiting past the bound (OMN-24052).

THE INCIDENT. From 2026-12-21T21:49Z the writer of the settings store fell behind and, after each lab update, was gone for 15
minutes and more. Every setting written in the next 15 hours was answered after 5 minutes to 2 h 47 min, its caller was told it had
failed, and nothing said why until a lane counted the queue by hand.

THE BOUND. A set waits 150 s for the store's answer and then reports a failure, so a record that has waited longer means someone was
told a setting was not written, or would have been. A writer that is well answers in under 4 s and one that restarts is back in
91 s (measured 2026-12-22), so neither reaches the bound.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from functools import partial

from omnimarket.models.silent_failure_alarm.ticket_cell import ticket_cell

from ..models.model_settings_wait_options import ModelSettingsWaitOptions
from .settings_wait_reader import writer_wait

SETTINGS_WAIT = "settings-store-wait"
_LANE = "silent-failure-alarm"
_FIX = (
    "read the group's member and lag on the dev broker, then the log of the settings store's writer (the dev-bus-settings member); "
    "do not write the setting again before you have read it back, because a queued write is still applied"
)

#: Records waiting for the writer, and how many of them have waited longer than the bound, at a time.
WriterWait = Callable[[datetime, int], tuple[int, int]]


@dataclass(frozen=True)
class SettingsWaitDecision:
    """ANSWERING, WAITING, UNKNOWN (the broker did not say) or UNCONFIGURED, with the alarm's texts when WAITING."""

    state: str
    alarm: bool = False
    friction_cells: str = ""
    alert_text: str = ""
    problem: str = ""


def decide_settings_wait(
    now: datetime,
    options: ModelSettingsWaitOptions | None,
    wait: WriterWait | None,
    ticket: str | None,
) -> SettingsWaitDecision:
    if options is None:
        return SettingsWaitDecision("UNCONFIGURED")
    bound_s = options.bound_s
    read = wait or partial(
        writer_wait,
        bus_lane=options.bus_lane,
        environment=options.environment,
        instance=options.instance,
        workspace_root=options.workspace_root,
    )
    try:
        waiting, overdue = read(now, bound_s)
    except Exception as exc:  # whatever kept the reading away, an unread queue is neither well nor an alarm
        return SettingsWaitDecision(
            "UNKNOWN", problem=f"{type(exc).__name__}: {exc}"[:300]
        )
    if overdue <= 0:
        return SettingsWaitDecision("ANSWERING")
    finding = (
        f"{waiting} records wait for the settings store's writer and {overdue} of them have waited longer than {bound_s} s, "
        "so settings that people and lanes write are not answered"
    )
    return SettingsWaitDecision(
        "WAITING",
        alarm=True,
        friction_cells=(
            f"FRICTION | lane={_LANE} | {ticket_cell(ticket)} | actor=launchd:{_LANE} | class={SETTINGS_WAIT} | "
            f"waiting={waiting} | overdue={overdue} | bound_s={bound_s} | "
            f"cost=est ~{overdue} settings or loads not written | {finding}; fix: {_FIX}"
        ),
        alert_text=f"SETTINGS STORE NOT ANSWERING {finding}; fix: {_FIX}",
    )


__all__ = [
    "SETTINGS_WAIT",
    "SettingsWaitDecision",
    "WriterWait",
    "decide_settings_wait",
]
