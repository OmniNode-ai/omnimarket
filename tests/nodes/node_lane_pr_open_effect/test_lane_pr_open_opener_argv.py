# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every argv the lane PR opener builds parses with the ``onex scm`` command (OMN-27013).

``ONEX_LANE`` is removed so ``--lane`` has to be on the argv: the host that runs the
tick sets no such variable, and a create without the option opens nothing.
"""

import asyncio
import subprocess
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import click
import pytest
from omnibase_core.container import ModelONEXContainer

from omnimarket.handlers.scm.scm_cli import scm_group
from omnimarket.nodes.node_lane_pr_open_effect.handlers import HandlerLanePrOpen
from omnimarket.nodes.node_lane_pr_open_effect.models import (
    EnumLanePrOpenOutcome,
    ModelLanePrOpenRequest,
)
from omnimarket.nodes.node_lane_pr_open_effect.runtime_lane_pr_open_tick import (
    run_tick,
    scm_pr_exists,
)

pytestmark = pytest.mark.unit

REPO = "OmniNode-ai/omnibase_infra"
BRANCH = "omn-27110-retire-legacy-member"


class NoRegisteredOpener:
    """A container with no opener registered, so the handler uses ``onex scm``."""

    def get_service_optional(self, _protocol: object) -> None:
        return None


@pytest.fixture
def argvs(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Record every argv run; answer each with an empty listing."""
    monkeypatch.delenv("ONEX_LANE", raising=False)
    seen: list[list[str]] = []

    def fake_run(argv: Sequence[str], **_: Any) -> subprocess.CompletedProcess[str]:
        seen.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, '{"result": {"prs": []}}\n', "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    return seen


def parse(argv: list[str]) -> dict[str, Any]:
    """Parse ``onex scm <verb> ...`` with the CLI's own command; a bad argv raises."""
    assert argv[:2] == ["onex", "scm"]
    verb, args = argv[2], argv[3:]
    command = scm_group.commands[verb]
    context: click.Context = command.make_context(verb, list(args))
    return context.params


def handle(raw: str) -> EnumLanePrOpenOutcome:
    handler = HandlerLanePrOpen(cast(ModelONEXContainer, NoRegisteredOpener()))
    return asyncio.run(handler.handle(ModelLanePrOpenRequest(raw_row=raw))).outcome


@pytest.mark.parametrize("base", ["", " | base=dev"])
def test_opener_argv_of_a_msg_row_parses_and_names_the_asking_lane(
    tmp_path: Path, argvs: list[list[str]], base: str
) -> None:
    body = tmp_path / "pr-body.md"
    body.write_text("Closes OMN-27110\n")
    outcome = handle(
        "2026-12-16T05:00:00Z | MSG | from=q-asking-lane | to=orchestrator | "
        f"ticket=OMN-27110 | needs=pr-open | repo={REPO} | branch={BRANCH} | "
        f"body={body}{base} | branch pushed, no PR opened"
    )
    assert outcome is EnumLanePrOpenOutcome.OPENED
    parsed = {argv[2]: parse(argv) for argv in argvs}
    assert set(parsed) == {"pr-list", "pr-create"}
    assert parsed["pr-create"]["lane"] == "q-asking-lane"


def test_opener_argv_of_a_terminal_row_names_the_lane_that_ended(
    tmp_path: Path, argvs: list[list[str]]
) -> None:
    body = tmp_path / "pr-body.md"
    body.write_text("Closes OMN-27110\n")
    handler_outcomes: list[EnumLanePrOpenOutcome] = []

    def open_pr(raw: str) -> Any:
        handler = HandlerLanePrOpen(cast(ModelONEXContainer, NoRegisteredOpener()))
        result = asyncio.run(handler.handle(ModelLanePrOpenRequest(raw_row=raw)))
        handler_outcomes.append(result.outcome)
        return result

    run_tick(
        rows=[
            "2026-12-16T05:00:00Z | TERMINAL | lane=q-ended-lane | ticket=OMN-27110 | "
            f"outcome=needs-pr-open | repo={REPO} | branch={BRANCH} | body={body} | done"
        ],
        pr_exists=lambda _repo, _branch: False,
        open_pr=open_pr,
        append=lambda _row: "",
        now=datetime.now(UTC),
        state_dir=tmp_path,
    )
    assert handler_outcomes == [EnumLanePrOpenOutcome.OPENED]
    parsed = {argv[2]: parse(argv) for argv in argvs}
    assert parsed["pr-create"]["lane"] == "q-ended-lane"


def test_opener_argv_of_the_tick_existence_check_parses(
    argvs: list[list[str]],
) -> None:
    assert scm_pr_exists(REPO, BRANCH) is False
    assert [argv[2] for argv in argvs] == ["pr-list", "pr-heads"]
    for argv in argvs:
        parse(argv)


def test_opener_argv_is_not_built_for_a_row_that_names_no_lane(
    tmp_path: Path, argvs: list[list[str]]
) -> None:
    body = tmp_path / "pr-body.md"
    body.write_text("x")
    outcome = handle(
        "2026-12-16T05:00:00Z | MSG | to=orchestrator | needs=pr-open | "
        f"repo={REPO} | branch={BRANCH} | body={body} | no from cell"
    )
    assert outcome is EnumLanePrOpenOutcome.REFUSED
    assert argvs == []
