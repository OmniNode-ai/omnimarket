# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Fakes of Linear and dod_verify for the closer's production sources, with the order of the Linear calls kept."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, cast

from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_sources import (
    LinearIssue,
    LiveSprintCloserSources,
    map_dod_checks,
)
from omnimarket.nodes.node_sprint_closer_effect.models import (
    ModelCheckResult,
    ModelSprintCloserPlan,
)

TEST_FILE = "tests/test_x.py"
FALSIFIER = f"uv run pytest {TEST_FILE} -q, failing at the merge base"


def description(*falsifiers: str) -> str:
    lines = [
        f"- [x] AC{n}: criterion -- falsifier: {text}"
        for n, text in enumerate(falsifiers or (FALSIFIER,), start=1)
    ]
    return "## Acceptance criteria\n\n" + "\n".join(lines) + "\n"


def checks(
    *commands: str,
    proof_class: str = "behavior",
    binds: tuple[str, ...] = ("AC1",),
    drafts: tuple[str, ...] = (),
) -> tuple[ModelCheckResult, ...]:
    """One passing dod_verify check, read through the closer's own mapping of the verifier's JSON."""
    return map_dod_checks(
        {
            "checks": [
                {
                    "evidence_id": "c1",
                    "status": "verified",
                    "binds_ac": list(binds),
                    "draft_binds_ac": list(drafts),
                    "proof_class": proof_class,
                    "test_commands": list(
                        commands or (f"uv run pytest {TEST_FILE} -q",)
                    ),
                }
            ]
        }
    )[2]


@dataclass
class Linear:
    body: str
    assignee: str | None = "Owner"
    state: str = "In Review"
    refuse_done: bool = False
    ignore_done: bool = False
    unread_after_done: bool = False
    calls: list[str] = field(default_factory=list)
    comments: list[str] = field(default_factory=list)

    def read_issue(self, ticket_id: str) -> LinearIssue:
        if self.unread_after_done and "set_done" in self.calls:
            self.calls.append("read_refused")
            raise RuntimeError("read failed")
        self.calls.append("read")
        return LinearIssue(
            identifier=ticket_id,
            title=ticket_id,
            description=self.body,
            state=self.state,
            assignee=self.assignee,
            child_count=0,
        )

    def comment(self, ticket_id: str, body: str) -> None:
        self.calls.append("comment")
        self.comments.append(body)

    def set_done(self, ticket_id: str) -> None:
        self.calls.append("set_done")
        if self.refuse_done:
            raise RuntimeError("transition refused")
        if not self.ignore_done:
            self.state = "Done"


@dataclass
class Dod:
    results: tuple[ModelCheckResult, ...]

    def run(
        self, ticket_id: str
    ) -> tuple[str | None, str | None, tuple[ModelCheckResult, ...]]:
        if not self.results:
            return None, "CONTRACT_MISSING", ()
        return "OmniNode-ai/x@abc:contracts/OMN-1.yaml", None, self.results


PLAN = ModelSprintCloserPlan(
    project_id="p", owner_assignees=("Owner",), actor="t (none)", dry_run=False
)


def sources(
    linear: Linear, results: tuple[ModelCheckResult, ...]
) -> LiveSprintCloserSources:
    return LiveSprintCloserSources(
        linear=cast(Any, linear), dod=cast(Any, Dod(results))
    )
