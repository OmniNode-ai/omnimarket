# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The decision over the hosts of the source that lists expected hosts (OMN-28247)."""

from datetime import datetime

from omnimarket.nodes.node_capture_silence_watch_effect.models import (
    ModelActorNewest,
    ModelExpectedHost,
    ModelHostFinding,
)
from omnimarket.nodes.node_capture_silence_watch_effect.models.enum_capture_watch_state import (
    EnumCaptureWatchState,
)


def judge_expected_hosts(
    expected: tuple[ModelExpectedHost, ...],
    observed: tuple[ModelActorNewest, ...],
    active_since: datetime,
    now: datetime,
    silence_seconds: int,
) -> tuple[ModelHostFinding, ...]:
    latest: dict[str, datetime] = {}
    for row in observed:
        current = latest.get(row.actor)
        if current is None or row.newest_at > current:
            latest[row.actor] = row.newest_at

    def make_finding(
        host: str, newest_at: datetime | None, expected_flag: bool
    ) -> ModelHostFinding:
        if newest_at is None:
            return ModelHostFinding(
                host=host,
                state=EnumCaptureWatchState.NO_EVENT,
                newest_at=None,
                age_seconds=None,
                expected=expected_flag,
            )
        age = (now - newest_at).total_seconds()
        if age < 0.0:
            age = 0.0
        age = float(age)
        state = (
            EnumCaptureWatchState.FRESH
            if age <= silence_seconds
            else EnumCaptureWatchState.SILENT
        )
        return ModelHostFinding(
            host=host,
            state=state,
            newest_at=newest_at,
            age_seconds=age,
            expected=expected_flag,
        )

    findings: list[ModelHostFinding] = []
    known: set[str] = set()
    for host in expected:
        names = (host.name, *host.aliases)
        known.update(names)
        newest_at: datetime | None = None
        for name in names:
            candidate = latest.get(name)
            if candidate is not None and (newest_at is None or candidate > newest_at):
                newest_at = candidate
        findings.append(make_finding(host.name, newest_at, True))
    for name, newest_at in latest.items():
        if name in known:
            continue
        if newest_at <= active_since:
            continue
        findings.append(make_finding(name, newest_at, False))
    findings.sort(key=lambda finding: finding.host)
    return tuple(findings)
