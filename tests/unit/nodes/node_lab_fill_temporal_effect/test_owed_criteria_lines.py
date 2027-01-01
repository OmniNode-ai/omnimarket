# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26961 AC4: a merged change that delivers part of its ticket queues the rest, once.

The merges are real commits of a throwaway clone, the ticket is read through a stand-in of the ticket read command, and
the line reaches the queue through the load the ``queue-load`` verb runs.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect import (
    runtime_lane_queue_fill as fill,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import lane_queue
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_lane_queue_limits import (
    ModelLaneQueueLimits,
)
from tests.nodes.node_lab_fill_temporal_effect.test_lane_queue_fill import _reader, _run

pytestmark = pytest.mark.unit

TICKET = "OMN-9001"
CRITERIA = (
    "- [x] AC1: the first thing -- falsifier: uv run pytest tests/a.py -q",
    "- [ ] AC2: the second thing -- falsifier: uv run pytest tests/b.py -q",
    "- [ ] AC3: the third thing -- falsifier: uv run pytest tests/c.py -q",
    "- [ ] AC4: the fourth thing -- falsifier: uv run pytest tests/d.py -q",
)


@pytest.fixture(autouse=True)
def _umbrella_tickets(monkeypatch: pytest.MonkeyPatch) -> None:
    """The queue's load reads the umbrella set from the environment before any overlay."""
    monkeypatch.setenv("ONEX_UMBRELLA_TICKETS", "OMN-1")


def _git(clone: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(clone), *args],
        check=True,
        capture_output=True,
        text=True,
        env=scrub_git_location_env(os.environ),
    )


def _merge(root: Path, number: int, ticket: str, contract: str) -> None:
    clone = root / "omnimarket"
    if not clone.exists():
        clone.mkdir()
        _git(clone, "init", "-q")
        _git(clone, "config", "user.email", "test@example.invalid")
        _git(clone, "config", "user.name", "test")
    (clone / "contracts").mkdir(exist_ok=True)
    (clone / "contracts" / f"{ticket}.yaml").write_text(contract, encoding="utf-8")
    _git(clone, "add", "-A")
    _git(clone, "commit", "-q", "--allow-empty", "-m", f"{ticket}: part (#{number})")
    _git(clone, "update-ref", "refs/remotes/origin/dev", "HEAD")


def _ticket_command(
    root: Path, state: str = "In Progress", criteria: tuple[str, ...] = CRITERIA
) -> str:
    script = root / "ticket_read.py"
    answer = {
        "payload": {
            "result": {
                "ticket_status": state,
                "description_body": "## Acceptance criteria\n\n" + "\n".join(criteria),
            }
        }
    }
    script.write_text(f"print({json.dumps(json.dumps(answer))})\n", encoding="utf-8")
    return f"{sys.executable} {script}"


def _queue(store: InMemoryFloorStateStore) -> HandlerFloorFillWorkQueue:
    return HandlerFloorFillWorkQueue(
        store=store, now=lambda: datetime.now(UTC), lease_ttl_seconds=600
    )


def _read(
    root: Path,
    store: InMemoryFloorStateStore,
    state: str = "In Progress",
    criteria: tuple[str, ...] = CRITERIA,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    config = fill.load_queue_config(str(root))
    return fill.queue_owed_criteria(
        config,
        _queue(store),
        {
            "ONEX_TICKET_READ_COMMAND": _ticket_command(root, state, criteria),
            **(env or {}),
        },
        lambda: datetime.now(UTC),
    )


def test_a_merge_that_leaves_criteria_out_queues_one_line_naming_them(
    tmp_path: Path,
) -> None:
    _merge(tmp_path, 7, TICKET, 'delivers: ["AC2"]\n')
    store = InMemoryFloorStateStore()

    answer = _read(tmp_path, store)

    assert answer["stored_names"] == ["owed-omnimarket-7"]
    cells = (_queue(store).document("owed-omnimarket-7") or "").split("\t")
    assert cells[1] == TICKET
    assert "proves: AC3, AC4" in cells[5].replace("\\n", "\n")
    assert _queue(store).pending() == ("owed-omnimarket-7",)


def test_a_second_read_of_the_same_merge_produces_none(tmp_path: Path) -> None:
    _merge(tmp_path, 7, TICKET, 'delivers: ["AC2"]\n')
    store = InMemoryFloorStateStore()
    _read(tmp_path, store)

    again = _read(tmp_path, store)

    assert again["stored_names"] == []
    assert len(_queue(store).rows()) == 1


@pytest.mark.parametrize(
    ("contract", "state"),
    [
        ('delivers: ["AC2", "AC3", "AC4"]\n', "In Progress"),
        ('summary: "no delivers list"\n', "In Progress"),
        ('delivers: ["AC2"]\n', "Done"),
        (
            'delivers: ["AC2"]\ndod_evidence:\n  - id: d\n    delivered_by:\n'
            "      - {label: AC3, change: omnibase_core#1}\n"
            "      - {label: AC4, change: omnibase_core#1}\n",
            "In Progress",
        ),
    ],
)
def test_nothing_owed_queues_nothing(tmp_path: Path, contract: str, state: str) -> None:
    _merge(tmp_path, 7, TICKET, contract)
    store = InMemoryFloorStateStore()

    assert _read(tmp_path, store, state)["stored_names"] == []
    assert _queue(store).rows() == {}


def test_a_label_a_later_merge_delivers_is_not_owed(tmp_path: Path) -> None:
    _merge(tmp_path, 7, TICKET, 'delivers: ["AC2"]\n')
    _merge(tmp_path, 8, TICKET, 'delivers: ["AC3", "AC4"]\n')
    store = InMemoryFloorStateStore()

    assert _read(tmp_path, store)["stored_names"] == []


def test_an_unreadable_ticket_is_read_again_next_pass(tmp_path: Path) -> None:
    _merge(tmp_path, 7, TICKET, 'delivers: ["AC2"]\n')
    store = InMemoryFloorStateStore()
    config = fill.load_queue_config(str(tmp_path))
    failing = {"ONEX_TICKET_READ_COMMAND": f"{sys.executable} -c raise(SystemExit(69))"}

    first = fill.queue_owed_criteria(
        config, _queue(store), failing, lambda: datetime.now(UTC)
    )

    assert first["unread"] == [TICKET]
    assert _read(tmp_path, store)["stored_names"] == ["owed-omnimarket-7"]


@pytest.mark.parametrize(
    ("falsifiers", "proves", "kind"),
    [
        (
            ("uv run pytest tests/c.py -q", "the deployed tick row read on the lab"),
            "proves: AC3",
            "kind: code",
        ),
        (
            ("the deployed tick row read on the lab", "the board shows it"),
            None,
            "kind: analysis",
        ),
    ],
)
def test_a_criterion_one_lane_cannot_show_still_gets_its_line(
    tmp_path: Path, falsifiers: tuple[str, str], proves: str | None, kind: str
) -> None:
    """The queue's load refuses such a label in ``proves:``; the follow-up names it and is stored all the same."""
    criteria = (
        f"- [ ] AC3: third -- falsifier: {falsifiers[0]}",
        f"- [ ] AC4: fourth -- falsifier: {falsifiers[1]}",
    )
    _merge(tmp_path, 7, TICKET, 'delivers: ["AC2"]\n')
    store = InMemoryFloorStateStore()

    answer = _read(tmp_path, store, criteria=criteria)

    assert answer["stored_names"] == ["owed-omnimarket-7"]
    brief = (_queue(store).document("owed-omnimarket-7") or "").split("\t")[5]
    lines = brief.split("\\n")
    assert kind in lines
    assert "AC3, AC4" in brief
    assert [each for each in lines if each.startswith("proves:")] == (
        [proves] if proves else []
    )


def _snapshot(tmp_path: Path) -> Path:
    state = tmp_path / "watcher.json"
    state.write_text(
        json.dumps(
            {
                "operator": "op",
                "prs": {
                    "omnimarket#9": {
                        "facts": {
                            "state": "open",
                            "repo": "omnimarket",
                            "author": "op",
                            "title": f"{TICKET}: rest",
                        }
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    return state


def test_a_ticket_with_an_open_change_is_read_after_it_closes(tmp_path: Path) -> None:
    _merge(tmp_path, 7, TICKET, 'delivers: ["AC2"]\n')
    store = InMemoryFloorStateStore()
    state = _snapshot(tmp_path)
    env = {"ONEX_PR_WATCHER_STATE": str(state)}

    held = _read(tmp_path, store, env=env)

    assert held["stored_names"] == []
    assert held["deferred"] == ["omnimarket#7 behind omnimarket#9"]
    after = _read(tmp_path, store)
    assert after["stored_names"] == ["owed-omnimarket-7"]
    assert after["deferred"] == []


def test_the_load_asks_the_reader_the_recheck_used(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _merge(tmp_path, 7, TICKET, 'delivers: ["AC2"]\n')
    made: list[object] = []

    def reader(environ: object) -> Any:
        made.append(environ)
        return lambda *_: ()

    monkeypatch.setattr(fill, "watcher_open_changes_reader", reader)

    assert _read(tmp_path, InMemoryFloorStateStore())["stored_names"]
    assert len(made) == 1, "the load read the snapshot once more by itself"


def test_a_settled_merge_is_not_named_as_deferred(tmp_path: Path) -> None:
    _merge(tmp_path, 7, TICKET, 'delivers: ["AC2"]\n')
    store = InMemoryFloorStateStore()
    _read(tmp_path, store)

    again = _read(
        tmp_path, store, env={"ONEX_PR_WATCHER_STATE": str(_snapshot(tmp_path))}
    )

    assert again["deferred"] == []


def test_a_change_that_opens_while_the_ticket_is_read_defers_the_line(
    tmp_path: Path,
) -> None:
    """The line is neither refused nor settled, so the merge is asked about again after that change (OMN-28116)."""
    _merge(tmp_path, 7, TICKET, 'delivers: ["AC2"]\n')
    store = InMemoryFloorStateStore()
    state = _snapshot(tmp_path)
    opened = state.read_text(encoding="utf-8")
    state.write_text('{"operator": "op", "prs": {}}', encoding="utf-8")
    command = _ticket_command(tmp_path)
    script = tmp_path / "ticket_read.py"
    script.write_text(
        f"import pathlib\npathlib.Path({str(state)!r}).write_text({opened!r})\n"
        + script.read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    env = {"ONEX_PR_WATCHER_STATE": str(state), "ONEX_TICKET_READ_COMMAND": command}

    first = fill.queue_owed_criteria(
        fill.load_queue_config(str(tmp_path)),
        _queue(store),
        env,
        lambda: datetime.now(UTC),
    )

    assert first["deferred"] == ["omnimarket#7 behind omnimarket#9"]
    assert first["stored_names"] == first["refused_names"] == []
    assert _read(tmp_path, store)["stored_names"] == ["owed-omnimarket-7"]


def test_the_queue_plan_step_the_fill_tick_runs_reads_the_owed_criteria(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The wiring: the schedule's plan step runs the read before it leases, so the line can be taken in the same pass."""
    calls: list[str] = []

    def read(*_args: object) -> dict[str, object]:
        calls.append("owed")
        return {"stored_names": [], "unread": [], "deferred": []}

    class _StopError(Exception):
        pass

    def stop(*_args: object, **_kwargs: object) -> object:
        calls.append("lanes")
        raise _StopError

    monkeypatch.setattr(fill, "queue_owed_criteria", read)
    monkeypatch.setattr(fill, "placement_settings", lambda _queue: object())
    monkeypatch.setattr(fill, "lane_rows", stop)
    monkeypatch.setattr(
        fill,
        "read_queue_limits",
        lambda *_args, **_kwargs: ModelLaneQueueLimits(max_parallel=20),
    )

    with pytest.raises(_StopError):
        fill._answer(
            argparse.Namespace(verb="queue-plan"),
            fill.load_queue_config(str(tmp_path)),
            _queue(InMemoryFloorStateStore()),
            {fill.ENV_STEP_KEY: "run/plan"},
            lambda: datetime.now(UTC),
        )

    assert calls == ["owed", "lanes"]


@pytest.mark.parametrize(
    ("owed_fails", "deferred"),
    [
        (False, ("omnimarket#7 behind omnimarket#9",)),
        (True, ("pass failed: RuntimeError",)),
    ],
)
def test_the_plan_the_schedule_keeps_names_the_deferred_changes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    owed_fails: bool,
    deferred: tuple[str, ...],
) -> None:
    """The whole plan step: a successful run keeps only what it prints, so the pair stands in the plan (OMN-28116)."""
    _merge(tmp_path, 7, TICKET, 'delivers: ["AC2"]\n')
    root = ["--registry-root", str(tmp_path)]
    settings = tmp_path / "settings.json"
    settings.write_text(
        lane_queue.ModelLaneQueueSettings(
            max_running_lanes=4,
            runner="/runner.py",
            place_flags=("--parent", "p"),
            secret_folder="/folder",
            secret_names=(),
        ).model_dump_json()
    )
    store = InMemoryFloorStateStore()
    assert _run(["queue-settings", "--file", str(settings), *root], store, {}) == 0
    capsys.readouterr()
    if owed_fails:

        def fails(*_args: object) -> dict[str, object]:
            raise RuntimeError("a text with a path in it")

        monkeypatch.setattr(fill, "queue_owed_criteria", fails)
    monkeypatch.setattr(
        fill,
        "read_queue_limits",
        lambda *_args, **_kwargs: ModelLaneQueueLimits(max_parallel=20),
    )
    rows = fill.load_queue_config(str(tmp_path))["lane_rows"]
    environ = {
        rows["command_env"]: _reader(tmp_path, [], truncated=False),
        fill.ENV_STEP_KEY: "run-1/plan",
        "ONEX_TICKET_READ_COMMAND": _ticket_command(tmp_path),
        "ONEX_PR_WATCHER_STATE": str(_snapshot(tmp_path)),
    }

    assert _run(["queue-plan", *root], store, environ) == 0

    plan = lane_queue.ModelLaneQueuePlan.model_validate_json(capsys.readouterr().out)
    assert plan.owed_criteria_deferred == deferred
    assert plan.take == ()
    assert _queue(store).pending() == ()


def test_one_plan_step_reads_the_ticket_of_an_owed_line_once(tmp_path: Path) -> None:
    """The load of the follow-up line checks the ticket the owed read already holds (OMN-28357)."""
    _merge(tmp_path, 7, TICKET, 'delivers: ["AC2"]\n')
    command = _ticket_command(tmp_path)
    log = tmp_path / "reads.log"
    script = tmp_path / "ticket_read.py"
    script.write_text(
        f"open({str(log)!r}, 'a').write('read\\n')\n"
        + script.read_text(encoding="utf-8"),
        encoding="utf-8",
    )

    answer = fill.queue_owed_criteria(
        fill.load_queue_config(str(tmp_path)),
        _queue(InMemoryFloorStateStore()),
        {"ONEX_TICKET_READ_COMMAND": command},
        lambda: datetime.now(UTC),
    )

    assert answer["stored_names"] == ["owed-omnimarket-7"]
    assert log.read_text(encoding="utf-8").splitlines() == ["read"]
