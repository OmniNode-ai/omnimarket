# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The opener names the branch a repository lands on and a body this host can read (OMN-27013).

Measured on the lab 2026-12-22 21:20Z and 21:25Z: every create of the tick ended in "operation 'pr_create' requires
base", because a needs=pr-open row names none, and a row whose body file is on the host that pushed the branch was
refused although the tick had written a body for it.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest

from omnimarket.handlers.declared_repositories import (
    UndeclaredRepositoryError,
    landing_branch,
)
from omnimarket.nodes.node_lane_pr_open_effect.handlers import HandlerLanePrOpen
from omnimarket.nodes.node_lane_pr_open_effect.models import (
    EnumLanePrOpenOutcome,
    ModelLanePrOpenRequest,
    ModelLanePrOpenResult,
)
from omnimarket.nodes.node_lane_pr_open_effect.runtime_lane_pr_open_tick import run_tick

pytestmark = pytest.mark.unit
NOW = datetime(2026, 12, 22, 21, 30, tzinfo=UTC)
REPO = "OmniNode-ai/omnimarket"


class _Opener:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str | None, str]] = []

    def has_open_pr(self, repo: str, branch: str) -> bool:
        return False

    def create_pr(
        self,
        repo: str,
        branch: str,
        base: str | None,
        title: str,
        body_file: str,
        lane: str,
    ) -> tuple[int, str]:
        self.calls.append((repo, branch, base, Path(body_file).read_text()))
        return (0, "ok") if base else (2, "operation 'pr_create' requires base")


class _Container:
    def __init__(self, opener: _Opener) -> None:
        self._opener = opener

    def get_service_optional(self, _protocol: object) -> object:
        return self._opener


def _msg(body: str, extra: str = "") -> str:
    return (
        "2026-12-22T21:00:00Z | MSG | from=lane-a | to=orchestrator | id=2026-12-22T21:00:00Z-lane-a | "
        f"ticket=OMN-27000 | needs=pr-open | repo={REPO} | branch=omn-27000-x | body={body}{extra} | lane-a pushed it"
    )


def _tick(row: str, tmp_path: Path) -> tuple[_Opener, list[str]]:
    opener, answers = _Opener(), []
    handler = HandlerLanePrOpen(cast(Any, _Container(opener)))
    run_tick(
        rows=(row,),
        pr_exists=lambda _repo, _branch: False,
        open_pr=lambda raw: asyncio.run(
            handler.handle(ModelLanePrOpenRequest(raw_row=raw))
        ),
        append=lambda answer: answers.append(answer) or "",
        now=NOW,
        state_dir=tmp_path / "state",
    )
    return opener, answers


def test_a_message_that_names_no_base_opens_on_the_declared_landing_branch(
    tmp_path: Path,
) -> None:
    body = tmp_path / "body.md"
    body.write_text("the lane's own body")
    opener, answers = _tick(_msg(str(body)), tmp_path)
    assert opener.calls == [(REPO, "omn-27000-x", "dev", "the lane's own body")]
    assert " | ACK | " in answers[0]


def test_a_message_whose_body_is_on_another_host_opens_with_the_body_the_tick_wrote(
    tmp_path: Path,
) -> None:
    opener, answers = _tick(_msg(str(tmp_path / "on-another-host.md")), tmp_path)
    assert len(opener.calls) == 1
    assert "opened by the pr-open tick" in opener.calls[0][3]
    assert " | ACK | " in answers[0]


def test_the_base_a_message_names_is_kept(tmp_path: Path) -> None:
    body = tmp_path / "body.md"
    body.write_text("b")
    opener, _answers = _tick(_msg(str(body), " | base=release"), tmp_path)
    assert opener.calls[0][2] == "release"


def test_a_repository_off_the_declared_list_is_refused_and_named(
    tmp_path: Path,
) -> None:
    with pytest.raises(UndeclaredRepositoryError, match="no-such-repo"):
        landing_branch("OmniNode-ai/no-such-repo")
    body = tmp_path / "body.md"
    body.write_text("b")
    opener = _Opener()
    handler = HandlerLanePrOpen(cast(Any, _Container(opener)))
    row = _msg(str(body)).replace(REPO, "OmniNode-ai/no-such-repo")
    result: ModelLanePrOpenResult = asyncio.run(
        handler.handle(ModelLanePrOpenRequest(raw_row=row))
    )
    assert result.outcome == EnumLanePrOpenOutcome.REFUSED
    assert "no-such-repo" in result.detail
    assert opener.calls == []
