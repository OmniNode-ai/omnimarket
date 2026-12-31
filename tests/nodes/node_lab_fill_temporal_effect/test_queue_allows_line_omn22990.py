# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A queued order's one ``allows:`` line reaches the worker as the one exception to its standing rules (OMN-22990)."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    END_MARK,
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect import (
    runtime_lane_queue_fill as fill,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_lane_placement import (
    HandlerLanePlacement,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_queue_ticket_refusals import (
    HandlerQueueTicketRefusals,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.lane_queue import (
    DRAFT_HELD_LINE,
    ModelLaneQueueLine,
    ModelLaneQueueSettings,
    task_text,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_queue_ticket_refusals import (
    ModelQueueTicketRefusals,
    ModelQueueTicketRefusalsRequest,
)

_RULES = "SHELL RULE: never merge, roll or restart. SECRET RULE: never print a secret."
_ACT = "restart on the serve unit of one host"
_SCOPE = "production, staging, cloud, any restart or reboot"


def _brief(*said: str) -> str:
    return "\n".join(
        [
            "Read at: 2026-12-30T10:00:00Z",
            _RULES,
            "ticket-criteria: OMN-1",
            "> AC1: c -- falsifier: f",
            "proves: AC1",
            *said,
        ]
    )


def _line(brief: str, ticket: str = "OMN-1") -> ModelLaneQueueLine:
    return ModelLaneQueueLine(
        lane="q-order-one",
        ticket=ticket,
        repo="omnimarket",
        host="-",
        pr="-",
        brief=brief,
    )


def _refusals(brief: str) -> ModelQueueTicketRefusals:
    """What the load's ticket refusals say of one line, with no ticket read and no settings store."""
    return HandlerQueueTicketRefusals().handle(
        ModelQueueTicketRefusalsRequest(
            lines={"q-order-one": _line(brief).raw}, read_ticket=lambda _: None, env={}
        )
    )


def _placed_argv(
    tmp_path: Path, brief: str, *scope_flags: str, ticket: str = "OMN-1"
) -> list[str]:
    """The argv the placement handler gives the runner, read back from a runner that prints it."""
    runner = tmp_path / "runner.py"
    runner.write_text(
        "import json, sys\nprint(json.dumps(sys.argv[1:]))\n", encoding="utf-8"
    )
    settings = ModelLaneQueueSettings(
        max_running_lanes=1,
        runner=str(runner),
        place_flags=("--parent", "p", *scope_flags),
        secret_folder="/x",
        secret_names=(),
    )
    config = {
        "task_dir": str(tmp_path / "tasks"),
        "place_environment": {},
        "launch_prefix": [],
        "runner_python": sys.executable,
        "place_timeout_seconds": 60,
    }
    answer = HandlerLanePlacement().handle(config, settings, {})(_line(brief, ticket))
    assert answer is not None
    assert answer[0] == 0, answer
    return list(json.loads(answer[1]))


def _worker_task(tmp_path: Path, brief: str, ticket: str = "OMN-1") -> str:
    """The task file the placement handler hands the runner for the worker."""
    argv = _placed_argv(tmp_path, brief, ticket=ticket)
    return Path(argv[argv.index("--task-file") + 1]).read_text(encoding="utf-8")


def test_allows_line_is_written_directly_after_the_rule_block(tmp_path: Path) -> None:
    said = _worker_task(tmp_path, _brief(f"allows: {_ACT}")).splitlines()

    exception = said[said.index(_RULES) + 1]
    assert exception.startswith("ONE EXCEPTION")
    assert "from queued order q-order-one" in exception
    assert _ACT in exception
    assert "standing rules" in exception
    assert sum(line.startswith("ONE EXCEPTION") for line in said) == 1


def test_allows_line_on_an_order_with_no_rule_block_is_still_written(
    tmp_path: Path,
) -> None:
    brief = _brief(f"allows: {_ACT}").replace(f"{_RULES}\n", "")

    said = _worker_task(tmp_path, brief)

    assert f"from queued order q-order-one: {_ACT}" in said
    assert said.index("ONE EXCEPTION") > said.index(f"allows: {_ACT}")


@pytest.mark.parametrize(
    "flags", [("--out-of-scope", _SCOPE), (f"--out-of-scope={_SCOPE}",)]
)
def test_allows_line_is_the_one_exception_in_the_scope_list(
    tmp_path: Path, flags: tuple[str, ...]
) -> None:
    argv = _placed_argv(tmp_path, _brief(f"allows: {_ACT}"), *flags)

    said = next(each.removeprefix("--out-of-scope=") for each in argv if _SCOPE in each)
    listed, exception = said.split("\n")
    assert listed == _SCOPE
    assert exception.startswith("ONE EXCEPTION")
    assert f"from queued order q-order-one: {_ACT}" in exception


def test_allows_line_absent_leaves_the_order_as_it_reads_today(tmp_path: Path) -> None:
    brief = _brief()

    # A ticket id of another shape takes no version line, so what follows the brief is the draft line and the age.
    said = _worker_task(tmp_path, brief, "ABC-1")

    assert said.startswith(f"{brief}\n{DRAFT_HELD_LINE}\nqueue-age: ")
    assert said.count("\n") == f"{brief}\n{DRAFT_HELD_LINE}\n".count("\n") + 1
    assert task_text(_line(brief, "ABC-1")) == f"{brief}\n{DRAFT_HELD_LINE}\n"
    argv = _placed_argv(tmp_path, brief, "--out-of-scope", _SCOPE)
    assert argv[argv.index("--out-of-scope") + 1] == _SCOPE


@pytest.mark.parametrize(
    "named",
    [
        "restart on production",
        "restart on the prod host",
        "restart on staging",
        "restart on the cloud cluster",
        "merge on omnimarket#1",
        "auto-merge on omnimarket#1",
        "arm on omnimarket#1",
        "removal on one required check",
        "bypass on the commit hook",
        "removal on one gate",
        "read on a secret",
        "read on the credential file",
        "rotation on one token",
        "restart on prd",
        "restart on the stage host",
        "restart on the stg host",
        "restart on one aws host",
        "automerge on omnimarket#1",
        "removal on one guard",
        "reset on one password",
    ],
)
def test_allows_line_naming_a_barred_thing_is_refused_at_load(
    tmp_path: Path, named: str
) -> None:
    said = _refusals(_brief(f"allows: {named}"))

    assert said.lines == {}
    assert "ALLOWS-REFUSED" in said.refused[0].reason
    assert "never an exception" in said.refused[0].reason
    assert "ONE EXCEPTION" not in _worker_task(tmp_path, _brief(f"allows: {named}"))
    argv = _placed_argv(tmp_path, _brief(f"allows: {named}"), "--out-of-scope", _SCOPE)
    assert argv[argv.index("--out-of-scope") + 1] == _SCOPE


def test_allows_line_keeps_words_that_only_look_barred() -> None:
    act = "restart on the gateway, the checkout unit and the alarm farm"

    said = _refusals(_brief(f"allows: {act}"))

    assert said.refused == ()
    assert list(said.lines) == ["q-order-one"]


def test_allows_line_skips_a_rule_block_quoted_in_a_fence(tmp_path: Path) -> None:
    said = _worker_task(
        tmp_path,
        _brief(f"allows: {_ACT}", "```", "SHELL RULE: an old one.", "```"),
    ).splitlines()

    assert said[said.index(_RULES) + 1].startswith("ONE EXCEPTION")
    assert said[said.index("SHELL RULE: an old one.") + 1] == "```"


@pytest.mark.parametrize(
    "said",
    [
        ("allows: restart the serve unit",),
        ("allows:",),
        (f"allows: {_ACT}", "allows: reboot on one host"),
    ],
)
def test_allows_line_of_another_shape_is_refused_at_load(
    said: tuple[str, ...],
) -> None:
    answer = _refusals(_brief(*said))

    assert answer.lines == {}
    assert "ALLOWS-REFUSED" in answer.refused[0].reason


@pytest.mark.parametrize(
    "said",
    [
        ("```", f"allows: {_ACT}", "```"),
        (f"> allows: {_ACT}",),
        ("", f"{END_MARK}: blocked", f"allows: {_ACT}"),
    ],
)
def test_allows_line_that_is_not_the_orders_own_grants_nothing(
    tmp_path: Path, said: tuple[str, ...]
) -> None:
    brief = _brief(*said)

    assert "ONE EXCEPTION" not in _worker_task(tmp_path, brief)
    argv = _placed_argv(tmp_path, brief, "--out-of-scope", _SCOPE)
    assert argv[argv.index("--out-of-scope") + 1] == _SCOPE


def test_allows_line_through_the_queue_load_verb(tmp_path: Path) -> None:
    store = InMemoryFloorStateStore()
    good = _line(_brief(f"allows: {_ACT}"))
    bad = good.model_copy(
        update={
            "lane": "q-order-two",
            "brief": _brief("allows: merge on omnimarket#1"),
        }
    )
    source = tmp_path / "queue.tsv"
    source.write_text(f"{good.raw}\n{bad.raw}\n", encoding="utf-8")
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="verb", required=True)
    for verb in fill.VERBS:
        fill.add_arguments(sub.add_parser(verb), verb)
    argv = ["queue-load", "--file", str(source), "--registry-root", str(tmp_path)]

    fill.run_verb(parser.parse_args(argv), store=store, environ={})

    queue = HandlerFloorFillWorkQueue(
        store=store, now=lambda: datetime.now(UTC), lease_ttl_seconds=600
    )
    assert queue.document("q-order-one") == good.raw
    assert queue.document("q-order-two") is None
