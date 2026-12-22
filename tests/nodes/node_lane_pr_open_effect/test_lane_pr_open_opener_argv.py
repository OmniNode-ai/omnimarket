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

from omnimarket.handlers import ledger_append_via_node as append_module
from omnimarket.handlers.scm.scm_cli import scm_group
from omnimarket.nodes.node_lane_pr_open_effect import runtime_lane_pr_open_tick as tick
from omnimarket.nodes.node_lane_pr_open_effect.handlers import HandlerLanePrOpen
from omnimarket.nodes.node_lane_pr_open_effect.models import (
    EnumLanePrOpenOutcome,
    ModelLanePrOpenRequest,
)
from omnimarket.nodes.node_lane_pr_open_effect.runtime_lane_pr_open_tick import (
    run_tick,
    scm_pr_exists,
)
from omnimarket.work_ledger_bus.cli import work_ledger_group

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


#: A host unit's declared append command, which names ``append`` itself (OMN-24562).
HOST_UNIT_APPEND = (
    "/py -m omnimarket.work_ledger_bus.cli append --bus-lane dev --omnibase-path /tmp"
)
#: A CronJob's declared append command: one program that forwards what follows its
#: first argument, the ``append`` subcommand, to the CLI.
WRAPPER_APPEND = "/tmp/bin/ledger-append"
WRAPPER_CLI = ["append", "--bus-lane", "dev", "--omnibase-path", "/tmp"]


def cli_args_of_append(command: str, argv: list[str]) -> list[str]:
    """The argv the append CLI receives when the unit's declared command runs ``argv``."""
    if command == WRAPPER_APPEND:
        assert argv[0] == WRAPPER_APPEND
        return [*WRAPPER_CLI, *argv[2:]]
    return argv[argv.index("append") :]


@pytest.mark.parametrize("command", [HOST_UNIT_APPEND, WRAPPER_APPEND])
def test_opener_argv_of_every_command_of_a_tick_pass_parses(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    argvs: list[list[str]],
    command: str,
) -> None:
    body = tmp_path / "pr-body.md"
    body.write_text("Closes OMN-27110\n")
    row = (
        "2026-12-16T05:00:00Z | TERMINAL | lane=q-ended-lane | ticket=OMN-27110 | "
        f"outcome=needs-pr-open | repo={REPO} | branch={BRANCH} | body={body} | done"
    )
    monkeypatch.setattr(
        tick,
        "process_environment",
        lambda: {
            "ONEX_LEDGER_HOST_NAME": "somehost",
            "ONEX_LEDGER_BUS_APPEND_COMMAND": command,
        },
    )
    monkeypatch.setattr(tick, "read_ledger_rows_via_node", lambda _r, _h, **_: (row,))
    monkeypatch.setattr(append_module.socket, "gethostname", lambda: "somehost")

    assert tick.main(["--state-dir", str(tmp_path / "state")]) == 0

    scm = [argv for argv in argvs if argv[:2] == ["onex", "scm"]]
    appends = [argv for argv in argvs if argv[:2] != ["onex", "scm"]]
    assert [argv[2] for argv in scm] == ["pr-list", "pr-heads", "pr-list", "pr-create"]
    for argv in scm:
        parse(argv)
    assert len(appends) == 1
    cli_argv = cli_args_of_append(command, appends[0])
    parsed = (
        work_ledger_group.commands["append"].make_context("append", cli_argv[1:]).params
    )
    assert parsed["lane"] == "lane-pr-open-tick"
