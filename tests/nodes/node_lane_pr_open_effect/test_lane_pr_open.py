# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A needs=pr-open TERMINAL-time MSG opens its pull request with no person (OMN-27013).

The row shape is the one the lane closeout writes (the lane runner
``needs_pr_open_msg_argv``): MSG, needs=pr-open, repo=, branch=, body=.
"""

import asyncio
from pathlib import Path
from typing import cast

import pytest
import yaml
from omnibase_core.container import ModelONEXContainer

from omnimarket.nodes.node_lane_pr_open_effect.handlers import HandlerLanePrOpen
from omnimarket.nodes.node_lane_pr_open_effect.models import (
    EnumLanePrOpenOutcome,
    ModelLanePrOpenRequest,
    ModelLanePrOpenResult,
)

pytestmark = pytest.mark.unit
PACKAGE = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_lane_pr_open_effect"
)


class FakeOpener:
    def __init__(self, *, open_heads: tuple[str, ...] = (), rc: int = 0) -> None:
        self.open_heads, self.rc = open_heads, rc
        self.created: list[tuple[str, str, str | None, str, str, str]] = []

    def has_open_pr(self, repo: str, branch: str) -> bool:
        return branch in self.open_heads

    def create_pr(
        self,
        repo: str,
        branch: str,
        base: str | None,
        title: str,
        body_file: str,
        lane: str,
    ) -> tuple[int, str]:
        self.created.append((repo, branch, base, title, body_file, lane))
        return self.rc, "boom" if self.rc else "ok"


class StubContainer:
    """The one container call the handler makes: an optional service lookup."""

    def __init__(self, opener: object | None) -> None:
        self._opener = opener

    def get_service_optional(self, _protocol: object) -> object | None:
        return self._opener


def row(body: str, *, needs: str = "pr-open", extra: str = "") -> str:
    return (
        "2026-12-16T05:00:00Z | MSG | from=q-5wmemberretire-0520c | id=2026-12-16T05:00:00Z-q | "
        f"to=orchestrator-31d9-swarm | ticket=OMN-27110 | needs={needs} | "
        f"repo=OmniNode-ai/omnibase_infra | branch=omn-27110-retire-legacy-member | body={body}{extra} | "
        "branch pushed, no PR opened"
    )


def run(opener: FakeOpener, raw: str) -> ModelLanePrOpenResult:
    return asyncio.run(
        HandlerLanePrOpen(cast(ModelONEXContainer, StubContainer(opener))).handle(
            ModelLanePrOpenRequest(raw_row=raw)
        )
    )


def test_a_needs_pr_open_row_opens_its_pull_request(tmp_path: Path) -> None:
    body = tmp_path / "pr-body.md"
    body.write_text("Closes OMN-27110\n")
    opener = FakeOpener()
    result = run(opener, row(str(body)))
    assert result.outcome is EnumLanePrOpenOutcome.OPENED
    assert opener.created == [
        (
            "OmniNode-ai/omnibase_infra",
            "omn-27110-retire-legacy-member",
            "dev",
            "OMN-27110: omn-27110-retire-legacy-member",
            str(body),
            "q-5wmemberretire-0520c",
        )
    ]


def test_a_branch_with_an_open_pull_request_is_not_opened_twice(tmp_path: Path) -> None:
    body = tmp_path / "pr-body.md"
    body.write_text("x")
    opener = FakeOpener(open_heads=("omn-27110-retire-legacy-member",))
    assert run(opener, row(str(body))).outcome is EnumLanePrOpenOutcome.ALREADY_OPEN
    assert opener.created == []


def test_a_failed_create_is_answered_with_its_output(tmp_path: Path) -> None:
    body = tmp_path / "pr-body.md"
    body.write_text("x")
    result = run(FakeOpener(rc=1), row(str(body)))
    assert result.outcome is EnumLanePrOpenOutcome.FAILED
    assert result.detail == "boom"


def test_a_row_of_another_kind_opens_nothing(tmp_path: Path) -> None:
    opener = FakeOpener()
    assert (
        run(opener, row(str(tmp_path / "b"), needs="land")).outcome
        is EnumLanePrOpenOutcome.NOT_NEEDS_PR_OPEN
    )
    assert (
        run(
            opener, "2026-12-16T05:00:00Z | TERMINAL | lane=x | needs=pr-open | t"
        ).outcome
        is EnumLanePrOpenOutcome.NOT_NEEDS_PR_OPEN
    )
    assert opener.created == []


def test_a_row_without_a_readable_body_is_refused(tmp_path: Path) -> None:
    opener = FakeOpener()
    result = run(opener, row(str(tmp_path / "missing.md")))
    assert result.outcome is EnumLanePrOpenOutcome.REFUSED
    assert opener.created == []


def test_the_contract_binds_the_handler() -> None:
    contract = yaml.safe_load((PACKAGE / "contract.yaml").read_text())
    assert contract["handler"]["class"] == "HandlerLanePrOpen"
    assert "event_bus" not in contract
    assert contract["runtime_dispatch"]["command_topic"] == (
        "onex.evt.omnimarket.work-ledger-row-accepted.v1"
    )
