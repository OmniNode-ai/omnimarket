# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Daily report check: milestone-first, every step named, no beta-board readiness count."""

from __future__ import annotations

import re

from omnimarket.nodes.node_daily_report_check_compute.models import (
    ModelDailyPathStep,
    ModelDailyReportCheckRequest,
    ModelDailyReportCheckResult,
    ModelDailyReportFinding,
    ModelDailyStepChange,
)

_RANK: dict[str, int] = {"fail": 0, "unread": 1, "pass": 2}

_BETA_LINE = re.compile(r"beta\s+(?:board|count)", re.IGNORECASE)
_BETA_BAD = re.compile(r"\d|\bready\b|\breadiness\b|\bgreen\b|\bscore\b", re.IGNORECASE)
_BETA_CLEAN = re.compile(r"\bretired\b|\bdeprecated\b", re.IGNORECASE)
_DAY_WORDS = re.compile(r"\byesterday\b", re.IGNORECASE)
_TODAY_WORDS = re.compile(r"\btoday\b", re.IGNORECASE)


def _milestone_first(text: str) -> ModelDailyReportFinding | None:
    first = next((line for line in text.splitlines() if line.strip()), "")
    if not first.strip().startswith("Milestone"):
        return ModelDailyReportFinding(
            rule="milestone_first",
            message="first non-empty line must start with 'Milestone'",
        )
    return None


def _no_step_scores(
    today_steps: tuple[ModelDailyPathStep, ...],
) -> ModelDailyReportFinding | None:
    if not today_steps:
        return ModelDailyReportFinding(
            rule="no_step_scores",
            message="today_steps is empty; no step scores supplied",
        )
    return None


def _step_missing(
    text: str, today_steps: tuple[ModelDailyPathStep, ...]
) -> list[ModelDailyReportFinding]:
    findings: list[ModelDailyReportFinding] = []
    for step in today_steps:
        if not re.search(re.escape(step.step), text, re.IGNORECASE):
            findings.append(
                ModelDailyReportFinding(
                    rule="step_missing",
                    message=f"step '{step.step}' not named in the report text",
                )
            )
    return findings


def _day_comparison(
    text: str, yesterday_steps: tuple[ModelDailyPathStep, ...]
) -> ModelDailyReportFinding | None:
    if yesterday_steps and not (_DAY_WORDS.search(text) and _TODAY_WORDS.search(text)):
        return ModelDailyReportFinding(
            rule="day_comparison",
            message="report must contain the words 'yesterday' and 'today' when yesterday_steps is non-empty",
        )
    return None


def _beta_board_count(text: str) -> list[ModelDailyReportFinding]:
    findings: list[ModelDailyReportFinding] = []
    for line in text.splitlines():
        if not _BETA_LINE.search(line):
            continue
        if _BETA_CLEAN.search(line) and not re.search(r"\d", line):
            continue
        if _BETA_BAD.search(line):
            findings.append(
                ModelDailyReportFinding(
                    rule="beta_board_count",
                    message=f"beta board count used as a readiness measure: {line.strip()}",
                )
            )
    return findings


def _diff(
    yesterday_steps: tuple[ModelDailyPathStep, ...],
    today_steps: tuple[ModelDailyPathStep, ...],
) -> list[ModelDailyStepChange]:
    y_map: dict[tuple[str, str], str] = {
        (s.environment, s.step): s.state for s in yesterday_steps
    }
    t_map: dict[tuple[str, str], str] = {
        (s.environment, s.step): s.state for s in today_steps
    }
    changes: list[ModelDailyStepChange] = []
    for key in sorted(set(y_map) | set(t_map)):
        env, step = key
        in_y = key in y_map
        in_t = key in t_map
        if in_t and not in_y:
            change = "new"
        elif in_y and not in_t:
            change = "dropped"
        else:
            yr = _RANK[y_map[key]]
            tr = _RANK[t_map[key]]
            if tr > yr:
                change = "improved"
            elif tr < yr:
                change = "regressed"
            else:
                change = "same"
        changes.append(
            ModelDailyStepChange(
                environment=env,
                step=step,
                yesterday=y_map.get(key, ""),
                today=t_map.get(key, ""),
                change=change,
            )
        )
    return changes


class HandlerDailyReportCheck:
    """Stateless, pure daily report verdict with ordered findings."""

    def handle(
        self, request: ModelDailyReportCheckRequest
    ) -> ModelDailyReportCheckResult:
        findings: list[ModelDailyReportFinding] = []

        mf = _milestone_first(request.text)
        if mf:
            findings.append(mf)

        ns = _no_step_scores(request.today_steps)
        if ns:
            findings.append(ns)

        findings.extend(_step_missing(request.text, request.today_steps))

        dc = _day_comparison(request.text, request.yesterday_steps)
        if dc:
            findings.append(dc)

        findings.extend(_beta_board_count(request.text))

        changes = _diff(request.yesterday_steps, request.today_steps)

        return ModelDailyReportCheckResult(
            ok=len(findings) == 0,
            changes=tuple(changes),
            findings=tuple(findings),
        )
