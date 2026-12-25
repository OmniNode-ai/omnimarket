# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Decide whether the landing controller itself merged anything while it held merges deferred (OMN-26950).

THE INCIDENT. The controller merged nothing from 14:22Z to 18:50Z on 2026-12-04 because its loaded
launchd plist still exported a variable the template had dropped. The zero-merge watch counted every
merge of the PR watcher, the controller's own and a person's alike, so nothing alarmed.

WHAT IS DECIDED. The controller's own decisions.jsonl: no row of kind=merge outcome=merged or
enqueued (a queue repo enqueues, it never merges) in the window while at least one PR was held on
a controller-route gate is an alarm. PR-route holds (CRITERIA_DRIFT, needs-proof) are the controller
rightly holding a PR that must change and never count. The finding names the gate mix and the newest
deferral's detail. A decisions file the caller could not read is UNKNOWN and raised too, because an
unread count is not a pass. A window of zero turns the measure off.
"""

from __future__ import annotations

from typing import Literal

from omnimarket.models.silent_failure_alarm.model_controller_merges_alarm import (
    ModelControllerMergesRequest,
    ModelControllerMergesResult,
)

LANE = "silent-failure-alarm"
TICKET = "OMN-26950"
FIX = (
    "read the newest deferral detail, then the controller's ticks.jsonl and the loaded launchd "
    "plist against the installed template (install.sh --refresh-install reloads a differing one)"
)

__all__ = ["HandlerControllerMergesAlarm", "ModelControllerMergesResult"]


class HandlerControllerMergesAlarm:
    """The controller's merges and deferrals over the window."""

    def handle(
        self, request: ModelControllerMergesRequest
    ) -> ModelControllerMergesResult:
        """Return MERGING, ZERO or UNKNOWN, with the alarm cells when not MERGING."""
        if not request.window_minutes:
            return ModelControllerMergesResult(alarm=False, state="MERGING")
        window = request.window_minutes
        if request.merged_in_window is None or request.deferred_in_window is None:
            finding = "the controller's decisions.jsonl is unreadable"
            state: Literal["UNKNOWN", "ZERO"] = "UNKNOWN"
        elif request.merged_in_window == 0 and request.deferred_in_window > 0:
            detail = request.newest_deferral_detail or "no detail recorded"
            finding = (
                f"the landing controller merged or enqueued 0 in the last {window} minutes with "
                f"{request.deferred_in_window} PRs held on controller-route gates"
                f"{f' ({request.gate_mix})' if request.gate_mix else ''}; newest deferral: {detail}"
            )
            state = "ZERO"
        else:
            return ModelControllerMergesResult(alarm=False, state="MERGING")
        cells = (
            f"FRICTION | lane={LANE} | ticket={TICKET} | actor=launchd:{LANE} | "
            f"class=controller-merges | window_minutes={window} | "
            f"cost=est ~{window} minutes of landing throughput | {finding}; fix: {FIX}"
        )
        return ModelControllerMergesResult(
            alarm=True,
            state=state,
            fix=FIX,
            friction_cells=cells,
            alert_text=f"CONTROLLER MERGES {finding}; fix: {FIX}",
        )
