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

import json
from collections import Counter
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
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

# Gates the controller holds a PR on because the PR itself has to change; lower-case substrings of a deferral's detail.
_PR_ROUTE_GATES = ("criteria_drift", "needs-proof", "needs proof")


def _stamped(text: str) -> datetime | None:
    try:
        return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    except ValueError:
        return None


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

    def tally(
        self, lines: Iterable[str], now: datetime, window_minutes: int
    ) -> tuple[int, int, int, str, str]:
        """(merged, enqueued, distinct PRs held on controller-route gates, newest deferral detail, gate mix).

        Counts the controller's own kind=merge rows of decisions.jsonl in the window before ``now``,
        one per subject. A queue repo's merge is outcome=enqueued, acted beside merged. A PR whose
        newest deferral is on its own gate (CRITERIA_DRIFT, needs-proof) is rightly held and not
        counted. The caller reads the file."""
        since = now - timedelta(minutes=window_minutes)
        merged, enqueued = set[str](), set[str]()
        newest_by: dict[str, tuple[datetime, str, bool]] = {}  # when, detail, own gate
        for line in lines:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict) or row.get("kind") != "merge":
                continue
            at = _stamped(str(row.get("ts") or ""))
            if at is None or not since < at <= now:
                continue
            who = str(row.get("subject") or "unknown")
            if row.get("outcome") == "merged":
                merged.add(who)
            elif row.get("outcome") == "enqueued":
                enqueued.add(who)
            elif row.get("outcome") == "deferred":
                detail = (
                    " ".join(str(row.get("detail") or "").split())
                    or "no detail recorded"
                )
                own = row.get("needs_proof") is True or row.get("pipeline") is True
                own = own or any(m in detail.lower() for m in _PR_ROUTE_GATES)
                if at >= newest_by.get(who, (at,))[0]:
                    newest_by[who] = (at, detail, own)
        acted = merged | enqueued
        held = {k: v for k, v in newest_by.items() if k not in acted and not v[2]}
        newest = max(held.values(), key=lambda v: v[0], default=None)
        mix = Counter(
            v[1].split(":", 1)[0].strip()[:60] or "no detail recorded"
            for v in held.values()
        ).most_common()
        return (
            len(merged),
            len(enqueued - merged),
            len(held),
            newest[1][:300] if newest else "",
            ", ".join(f"{gate} x{n}" for gate, n in mix),
        )
