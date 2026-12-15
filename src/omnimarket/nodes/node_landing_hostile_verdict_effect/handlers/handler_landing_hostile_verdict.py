# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The verdict of one Hostile Reviewer job, read once per job (OMN-19998)."""

from __future__ import annotations

from collections.abc import Callable

from omnimarket.nodes.node_landing_hostile_verdict_effect.models.model_landing_hostile_verdict import (
    ModelLandingHostileVerdictRequest,
    ModelLandingHostileVerdictResult,
)


class HandlerLandingHostileVerdict:
    """Read a job's log tail with the reader handed in; a job read before gives its memorised verdict."""

    def __init__(
        self,
        job_log_tail: Callable[[str, str], str | None] | None,
        verdict_of: Callable[[str | None], str | None],
    ) -> None:
        self._job_log_tail = job_log_tail
        self._verdict_of = verdict_of

    def handle(
        self, request: ModelLandingHostileVerdictRequest
    ) -> ModelLandingHostileVerdictResult:
        short, job = request.short, request.job
        if job is None:
            return ModelLandingHostileVerdictResult(verdict=None)
        mem = (request.memory or {}).get(short) or {}
        if mem.get("job") == job and "verdict" in mem:
            verdict = mem["verdict"]
            return ModelLandingHostileVerdictResult(
                verdict=verdict if isinstance(verdict, str) else None
            )
        try:
            text = (
                self._job_log_tail(short, job)
                if self._job_log_tail is not None
                else None
            )
        except (
            Exception
        ):  # an unread log is an unread verdict: degraded, one fresh run decides it
            text = None
        verdict = self._verdict_of(text)
        memory = (
            {"job": job, "verdict": verdict, "at": request.now}
            if text is not None
            else None
        )
        return ModelLandingHostileVerdictResult(
            verdict=verdict, memory=memory, log_read=True
        )
