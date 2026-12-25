# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
# unimported-handler-allow: pure functions imported by handler_ci_job_record_collect, not a routed handler
"""Name every declared job limit below the limit the collected records compute (OMN-28197).

The computed limit of a job is the percentile of its durations times the headroom factor, rounded up, all three
from the contract's ``settings.defaults``. A successful run gives its duration. A run cut at its limit is
censored: it enters at that limit, a lower bound, never at the time its log ran to. Other runs size nothing.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from importlib import resources
from typing import Any

import yaml

from omnimarket.models.ci_job_record import ModelCiJobRecord
from omnimarket.nodes.node_ci_job_record_collect_effect.models import (
    ModelCiJobLimitFinding,
)


def contract_defaults() -> dict[str, Any]:
    """The node's ``settings.defaults`` block."""
    text = (
        resources.files("omnimarket.nodes.node_ci_job_record_collect_effect")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    return dict(yaml.safe_load(text)["settings"]["defaults"])


def declared_below_computed(
    records: Iterable[ModelCiJobRecord],
) -> tuple[ModelCiJobLimitFinding, ...]:
    """One finding per repository and job whose newest declared limit is below the computed one."""
    sizing = contract_defaults()
    percentile = float(sizing["limit_percentile"])
    headroom = float(sizing["limit_headroom_factor"])
    step = int(sizing["limit_round_up_minutes"])

    jobs: dict[tuple[str, str], list[ModelCiJobRecord]] = {}
    for record in records:
        jobs.setdefault((record.repository, record.job), []).append(record)

    findings: list[ModelCiJobLimitFinding] = []
    for (repository, job), runs in sorted(jobs.items()):
        minutes: list[float] = []
        censored = 0
        for run in runs:
            if run.conclusion == "success":
                minutes.append((run.end - run.start).total_seconds() / 60)
            elif run.ended_at_declared_limit and run.declared_limit_minutes:
                minutes.append(float(run.declared_limit_minutes))
                censored += 1
        known = [r for r in runs if r.declared_limit_minutes is not None]
        if not minutes or not known:
            continue
        declared = max(known, key=lambda r: r.end).declared_limit_minutes
        assert declared is not None
        # Nearest rank.
        rank = math.ceil(len(minutes) * percentile / 100)
        value = sorted(minutes)[rank - 1]
        computed = math.ceil(value * headroom / step) * step
        if declared < computed:
            findings.append(
                ModelCiJobLimitFinding(
                    repository=repository,
                    job=job,
                    declared_limit_minutes=declared,
                    computed_limit_minutes=computed,
                    sampled_runs=len(minutes),
                    censored_runs=censored,
                )
            )
    return tuple(findings)
