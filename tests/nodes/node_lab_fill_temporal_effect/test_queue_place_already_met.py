# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""queue-place reads whether a line's criteria already pass before it sends a model job (OMN-28209).

The read-first command is faked: the lab unit's output is a canned answer, and the unit's own script is run here against a
stand-in command in a scratch repository.
"""

from __future__ import annotations

import argparse
import io
import json
import re
import shlex
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.handlers.overlay_store import customer_path_settings
from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore
from omnimarket.handlers.rsd_version import contract_default_settings, load_rsd_settings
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
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_queue_already_met import (
    UNIT_SCRIPT,
    HandlerQueueAlreadyMet,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_queue_places import (
    HandlerQueuePlaces,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_already_met import (
    EnumAlreadyMet,
    ModelAlreadyMetRequest,
    ModelAlreadyMetSettings,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_lane_queue_limits import (
    ModelLaneQueueLimits,
)
from omnimarket.nodes.node_lane_fill_tick_effect import runtime_fill_tick
from tests.nodes.node_lane_fill_tick_effect.test_lane_fill_tick import _Lab, _settings

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 23, 5, 0, tzinfo=UTC)
HEAD = "a" * 40
TICKET = "OMN-16"  # last digit 6: version 2 with the split on
NO_DEADLINE = datetime.max.replace(tzinfo=UTC)
FALSIFIER = "uv run pytest tests/test_a.py -q"
BRIEF = (
    f"## Task\nfix a\nticket-criteria: {TICKET}\n"
    f"> - [ ] AC1: a -- falsifier: `{FALSIFIER}`\nproves: AC1"
)
SPLIT_ON = contract_default_settings().model_copy(update={"split_enabled": True})
CONTROL_RULE = {"control": [0, 5], "v11": [3, 4, 8, 9], "v2": [1, 2, 6, 7]}
BOUNDS = lane_queue.ModelLaneQueueBounds(
    max_parallel=2,
    max_attempts=3,
    shortfall_percent=25,
    settle_seconds=900,
    claim_grace_seconds=900,
    claim_lookback_seconds=10800,
    max_restarts=1,
    max_stop_answers_in_a_row=3,
    pool_host="lab",
)


def _said(verdict: str, exit_code: int = 0) -> str:
    return (
        f"criterion=AC1 exit={exit_code} command={FALSIFIER}\n"
        "  | 3 passed in 0.10s\n"
        f"{verdict}\n"
    )


NOTHING_CHANGED = _said(f"RSD-READ-FIRST NOTHING-CHANGED ticket={TICKET} head={HEAD}")


class _Unit:
    """The lab-work command, faked: records each command line and answers ``answer``."""

    def __init__(self, answer: tuple[int, str] | None | Exception) -> None:
        self.answer = answer
        self.sent: list[list[str]] = []
        # What happens elsewhere while the reading runs.
        self.meanwhile: Callable[[], None] = lambda: None

    def __call__(self, argv: Sequence[str], limit: int) -> tuple[int, str] | None:
        self.sent.append(list(argv))
        self.meanwhile()
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def _handler(
    unit: _Unit,
    *,
    host: str = "lab-a",
    head: str | None = HEAD,
    rsd=SPLIT_ON,
) -> HandlerQueueAlreadyMet:
    return HandlerQueueAlreadyMet(
        settings=ModelAlreadyMetSettings(host=host),
        rsd=rsd,
        command=("lab-work", "run"),
        head_of=lambda _repo: head,
        run=unit,
    )


def _request(
    brief: str = BRIEF, ticket: str = TICKET, pr: str = "-"
) -> ModelAlreadyMetRequest:
    return ModelAlreadyMetRequest(
        lane="q-a", ticket=ticket, repo="omnimarket", brief=brief, pr=pr
    )


def _queue(
    ticket: str = TICKET, clock: list[datetime] | None = None
) -> HandlerFloorFillWorkQueue:
    at = clock if clock is not None else [NOW]
    queue = HandlerFloorFillWorkQueue(
        store=InMemoryFloorStateStore(), now=lambda: at[0], lease_ttl_seconds=600
    )
    brief = BRIEF.replace(TICKET, ticket).replace("\n", "\\n")
    queue.enqueue_documents(
        {"q-a": f"q-a\t{ticket}\tomnimarket\tlab\t-\t{brief}\tsonnet"}
    )
    return queue


class _Run:
    """The fill's queue-place step over one line, with the placer and the lab command faked."""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        unit: _Unit,
        *,
        host: str = "lab-a",
        split: bool = True,
        digit_rule: dict[str, list[int]] | None = None,
        ticket: str = TICKET,
        refusal: str = "",
        meanwhile: Callable[[_Run], None] | None = None,
        while_writing: Callable[[_Run], None] | None = None,
        start_by: datetime = NO_DEADLINE,
        append_command: str = "",
        append_timeout: int = 0,
    ) -> None:
        self.placed: list[lane_queue.ModelLaneQueueLine] = []
        self.rows: list[str] = []
        self.refusal = refusal
        self.while_writing = while_writing
        self.clock = [NOW]
        self.unit = unit
        self.queue = _queue(ticket, self.clock)
        if meanwhile is not None:
            unit.meanwhile = lambda: meanwhile(self)
        self.store = InMemoryOverlayStore()
        monkeypatch.setattr(
            customer_path_settings,
            "declared_store_from_inputs",
            lambda *_: self.store,
        )
        _write(self.store, "lane_queue_read_first", {"host": host})
        rsd_document: dict[str, object] = {"split_enabled": split}
        if digit_rule is not None:
            rsd_document["digit_rule"] = digit_rule
        _write(self.store, "rsd_version", rsd_document)
        monkeypatch.setattr(fill, "clone_head", lambda *_: HEAD)
        monkeypatch.setattr(fill, "run_unit", unit)
        monkeypatch.setattr(fill, "placement_settings", lambda _queue: None)
        monkeypatch.setattr(fill, "store_secrets", lambda *_: {})
        monkeypatch.setattr(fill, "runner_placer", lambda *_: self._place)
        if not append_command:
            monkeypatch.setattr(fill, "ledger_appender", lambda *_: self._append)
        monkeypatch.setattr(fill, "start_until", lambda *_, **__: start_by)
        config = fill.load_queue_config(str(tmp_path))
        if append_timeout:
            config["ledger_append"]["timeout_seconds"] = append_timeout
        plan = lane_queue.plan_tick(
            self.queue,
            placer="run-1",
            room=1,
            claimed=(),
            now=NOW,
            bounds=BOUNDS,
            places=HandlerQueuePlaces(),
        )
        monkeypatch.setattr(sys, "stdin", io.StringIO(plan.model_dump_json()))
        args = argparse.Namespace(verb="queue-place", registry_root=str(tmp_path))
        environ = (
            {config["ledger_append"]["command_env"]: append_command}
            if append_command
            else {}
        )
        self.answer = json.loads(
            fill._answer(args, config, self.queue, environ, lambda: self.clock[0])
        )

    def _place(self, line: lane_queue.ModelLaneQueueLine) -> tuple[int, str]:
        self.placed.append(line)
        return 0, "placed"

    def _append(self, row: str, _request_id: str) -> str:
        self.rows.append(row)
        if self.while_writing is not None:
            self.while_writing(self)
        return self.refusal

    @property
    def outcome(self) -> str:
        return str(self.answer["placements"][0]["outcome"])


def _write(
    store: InMemoryOverlayStore, overlay: str, document: dict[str, object]
) -> None:
    import asyncio

    asyncio.run(
        store.write_version(
            {
                "overlay_id": overlay,
                "document": document,
                "loaded_at": "2026-12-23T00:00:00+00:00",
            }
        )
    )


def test_nothing_changed_starts_no_job_and_ends_the_line_done(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    run = _Run(monkeypatch, tmp_path, _Unit((0, NOTHING_CHANGED)))
    assert run.placed == []
    assert run.outcome == "already-met"
    assert run.answer["placed"] == 0
    assert run.answer["shortfall"] == ""
    assert run.queue.counts()["done"] == 1
    (row,) = run.rows
    assert f"command={FALSIFIER}" in row
    assert "exit=0" in row
    assert "3 passed in 0.10s" in row


def test_nothing_changed_runs_the_settings_command_on_the_named_host(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    run = _Run(monkeypatch, tmp_path, _Unit((0, NOTHING_CHANGED)))
    (argv,) = run.unit.sent
    assert argv[argv.index("--host") + 1] == "lab-a"
    assert argv[argv.index("--sha") + 1] == HEAD
    assert argv[argv.index("--repo") + 1] == "OmniNode-ai/omnimarket"
    spans = re.findall(r"`([^`]+)`", SPLIT_ON.v2_steps)
    (command,) = [s for s in spans if "node_rsd_read_first_effect" in s]
    words = argv[argv.index("-c") + 4 :]
    assert words[:3] == shlex.split(command)[:3]
    assert words[words.index("--ticket") + 1] == TICKET
    assert words[words.index("--labels") + 1] == "AC1"
    assert FALSIFIER in argv[argv.index("-c") + 2]


def test_nothing_changed_line_is_never_reopened(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    run = _Run(monkeypatch, tmp_path, _Unit((0, NOTHING_CHANGED)))
    later = lane_queue.plan_tick(
        run.queue,
        placer="run-2",
        room=1,
        claimed=(),
        now=NOW + timedelta(seconds=BOUNDS.claim_grace_seconds + 60),
        bounds=BOUNDS,
        places=HandlerQueuePlaces(),
    )
    assert later.take == ()
    assert later.never_started == ()


@pytest.mark.parametrize(
    ("exit_code", "verdict"), [(0, "PROCEED"), (1, "NOTHING-CHANGED")]
)
def test_nothing_changed_unit_script_runs_the_command_and_puts_the_verdict_last(
    tmp_path: Path, exit_code: int, verdict: str
) -> None:
    stand_in = tmp_path / "stand_in.py"
    stand_in.write_text(
        "import sys\n"
        "criteria, tree = sys.argv[1], sys.argv[2]\n"
        f"print('RSD-READ-FIRST {verdict} ' + open(criteria).read().strip())\n"
        "print('criterion=AC1 exit=0 command=x')\n"
        "print('\\n'.join(f'  | line {n}' for n in range(9)))\n"
        f"sys.exit({exit_code})\n"
    )
    tree = tmp_path / "tree"
    tree.mkdir()
    for words in (
        ("init", "-q"),
        (
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.invalid",
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            "t",
        ),
    ):
        subprocess.run(
            ["git", *words], cwd=tree, check=True, env=scrub_git_location_env()
        )
    done = subprocess.run(
        [
            sys.executable,
            "-c",
            UNIT_SCRIPT,
            "quoted",
            "30",
            sys.executable,
            "$STAND_IN_DIR/stand_in.py",
            "{criteria_file}",
            "{worktree}",
        ],
        cwd=tree,
        env={**scrub_git_location_env(), "STAND_IN_DIR": str(tmp_path)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == exit_code, done.stderr
    assert done.stdout.splitlines() == [
        "criterion=AC1 exit=0 command=x",
        "  | line 6",
        "  | line 7",
        "  | line 8",
        f"RSD-READ-FIRST {verdict} quoted",
    ]
    head = subprocess.run(
        ["git", "rev-parse", "HEAD", "refs/remotes/origin/HEAD"],
        cwd=tree,
        env=scrub_git_location_env(),
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    assert head[0] == head[1]


@pytest.mark.parametrize(
    "answer",
    [
        (0, _said("RSD-READ-FIRST PROCEED reason=AC1: exit 1", exit_code=1)),
        (1, "No module named omnimarket.nodes.node_rsd_read_first_effect"),
        (75, ""),
        None,
        OSError("no such file"),
    ],
    ids=["proceed", "cannot-run", "no-host", "time-limit", "no-command"],
)
def test_proceed_places_the_job_as_before(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    answer: tuple[int, str] | None | Exception,
) -> None:
    run = _Run(monkeypatch, tmp_path, _Unit(answer))
    assert len(run.unit.sent) == 1
    assert [line.lane for line in run.placed] == ["q-a"]
    assert run.placed[0].brief == BRIEF
    assert run.outcome == "placed"
    assert run.rows == []


@pytest.mark.parametrize(("host", "split"), [("", True), ("lab-a", False)])
def test_proceed_with_the_step_off_or_another_version_sends_no_unit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, host: str, split: bool
) -> None:
    run = _Run(
        monkeypatch, tmp_path, _Unit((0, NOTHING_CHANGED)), host=host, split=split
    )
    assert run.unit.sent == []
    assert run.outcome == "placed"


@pytest.mark.parametrize(
    "request_",
    [
        _request(pr="omnimarket#1"),
        _request(brief=BRIEF + "\nkind: analysis"),
        _request(brief="## Task\nfix a\nproves: AC1"),
        _request(ticket="OMN-13"),
        _request(ticket="OMN-15"),
    ],
    ids=["has-pr", "read-only", "no-quoted-criteria", "version-1.1", "control"],
)
def test_proceed_for_a_line_the_reading_does_not_cover(
    request_: ModelAlreadyMetRequest,
) -> None:
    unit = _Unit((0, NOTHING_CHANGED))
    assert _handler(unit).handle(request_).verdict is EnumAlreadyMet.PROCEED
    assert unit.sent == []


@pytest.mark.parametrize(
    "handler",
    [
        _handler(_Unit((0, NOTHING_CHANGED)), head=None),
        _handler(
            _Unit((0, NOTHING_CHANGED)),
            rsd=SPLIT_ON.model_copy(update={"v2_steps": "no command here"}),
        ),
        _handler(
            _Unit(
                (
                    0,
                    _said(
                        f"RSD-READ-FIRST NOTHING-CHANGED ticket={TICKET} head={'b' * 40}"
                    ),
                )
            )
        ),
        _handler(
            _Unit((0, f"RSD-READ-FIRST NOTHING-CHANGED ticket={TICKET} head={HEAD}\n"))
        ),
        _handler(
            _Unit(
                (
                    0,
                    _said(
                        f"RSD-READ-FIRST NOTHING-CHANGED ticket={TICKET} head={HEAD}",
                        exit_code=1,
                    ),
                )
            )
        ),
    ],
    ids=["no-head", "no-command", "other-head", "no-reading", "failed-reading"],
)
def test_proceed_on_any_doubt(handler: HandlerQueueAlreadyMet) -> None:
    assert handler.handle(_request()).verdict is EnumAlreadyMet.PROCEED


def test_proceed_from_a_handler_built_with_no_arguments() -> None:
    result = HandlerQueueAlreadyMet().handle(_request())

    assert result.verdict is EnumAlreadyMet.PROCEED
    assert result.reason == "the step is off: no reading host is set"


def test_proceed_when_the_run_has_no_time_for_the_reading(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    store = InMemoryOverlayStore()
    monkeypatch.setattr(
        customer_path_settings, "declared_store_from_inputs", lambda *_: store
    )
    _write(store, "lane_queue_read_first", {"host": "lab-a"})
    unit = _Unit((0, NOTHING_CHANGED))
    monkeypatch.setattr(fill, "run_unit", unit)
    read = fill.already_met_reader(
        fill.load_queue_config(str(tmp_path)), {}, lambda: NOW, str(tmp_path)
    )
    assert read is not None
    line = lane_queue.ModelLaneQueueLine(
        lane="q-a", ticket=TICKET, repo="omnimarket", host="lab", pr="-", brief=BRIEF
    )
    assert read(line, NOW + timedelta(seconds=10), lambda: True) is None
    assert unit.sent == []


def test_close_path_row_names_the_state_the_ticket_and_the_readings(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    run = _Run(monkeypatch, tmp_path, _Unit((0, NOTHING_CHANGED)))
    (row,) = run.rows
    cells = row.split(" | ")
    assert cells[1] == "STATUS"
    assert "state=already-met" in cells
    assert f"ticket={TICKET}" in cells
    assert f"head={HEAD}" in cells
    assert cells[-1].startswith("readings=criterion=AC1 exit=0 command=")


def test_close_path_a_line_that_is_placed_appends_no_row(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    proceed = (0, _said("RSD-READ-FIRST PROCEED reason=AC1: exit 1", exit_code=1))
    assert _Run(monkeypatch, tmp_path, _Unit(proceed)).rows == []


def test_close_path_the_step_holds_no_ticket_writer() -> None:
    """Its only effects are the lab command, the ledger row and the queue's own row."""
    root = Path(fill.__file__).parent
    source = (root / "handlers" / "handler_queue_already_met.py").read_text()
    assert "linear" not in source.lower()
    assert "save_issue" not in source


@pytest.mark.parametrize(
    ("ticket", "version"),
    [("OMN-15", "control"), ("OMN-13", "1.1")],
    ids=["control", "version-1.1"],
)
def test_presend_only_version_2_other_versions_are_sent_unchanged(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, ticket: str, version: str
) -> None:
    run = _Run(
        monkeypatch,
        tmp_path,
        _Unit((0, NOTHING_CHANGED)),
        ticket=ticket,
        digit_rule=CONTROL_RULE,
    )
    (sent,) = run.placed
    assert sent == lane_queue.ModelLaneQueueLine(
        lane="q-a",
        ticket=ticket,
        repo="omnimarket",
        host="lab",
        pr="-",
        brief=BRIEF.replace(TICKET, ticket),
    )
    stored = load_rsd_settings({}, store=run.store)
    assert f"rsd-version: {version}" in lane_queue.task_text(sent, rsd=stored)
    assert run.unit.sent == []
    assert run.rows == []
    sys.stdout.write(
        f"{ticket} rsd-version={version} outcome={run.outcome} units=0 rows=0\n"
    )


def test_presend_only_version_2_a_version_2_job_is_read(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    run = _Run(monkeypatch, tmp_path, _Unit((0, NOTHING_CHANGED)))
    assert len(run.unit.sent) == 1
    assert run.placed == []


def test_receipt_first_a_refused_row_places_the_job_as_before(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    run = _Run(
        monkeypatch,
        tmp_path,
        _Unit((0, NOTHING_CHANGED)),
        refusal="append refused: bus timeout",
    )
    assert len(run.rows) == 1
    assert [line.lane for line in run.placed] == ["q-a"]
    assert run.outcome == "placed"
    assert "reason" not in (run.queue.row("q-a") or {})


def test_receipt_first_a_lease_lost_during_the_reading_writes_no_row(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def taken_over(run: _Run) -> None:
        run.clock[0] = NOW + timedelta(seconds=700)
        assert run.queue.lease("q-a", "run-2")

    run = _Run(monkeypatch, tmp_path, _Unit((0, NOTHING_CHANGED)), meanwhile=taken_over)
    assert run.rows == []
    assert run.placed == []
    assert run.outcome == "lost-lease"
    row = run.queue.row("q-a") or {}
    assert (row["holder"], row["state"]) == ("run-2", "leased")


def test_receipt_first_the_lease_is_renewed_before_the_row(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A reading that ends 590 s into a 600 s lease, and a row write of 60 s: no other placer takes the line meanwhile."""
    taken: list[bool] = []

    def slow_reading(run: _Run) -> None:
        run.clock[0] = NOW + timedelta(seconds=590)

    def slow_write(run: _Run) -> None:
        run.clock[0] = NOW + timedelta(seconds=650)
        taken.append(run.queue.lease("q-a", "run-2"))

    run = _Run(
        monkeypatch,
        tmp_path,
        _Unit((0, NOTHING_CHANGED)),
        meanwhile=slow_reading,
        while_writing=slow_write,
    )
    assert taken == [False]
    assert run.outcome == "already-met"
    assert len(run.rows) == 1
    assert (run.queue.row("q-a") or {})["state"] == "done"


def test_receipt_first_a_renewed_lease_outlasts_the_ledger_write(
    tmp_path: Path,
) -> None:
    config = fill.load_queue_config(str(tmp_path))
    assert int(config["ledger_append"]["timeout_seconds"]) < int(
        config["lease_ttl_seconds"]
    )


def test_receipt_first_no_placement_starts_after_the_deadline(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def advance_meanwhile(run: _Run) -> None:
        run.clock[0] = NOW + timedelta(seconds=150)

    def advance_while_writing(run: _Run) -> None:
        run.clock[0] = NOW + timedelta(seconds=210)

    run = _Run(
        monkeypatch,
        tmp_path,
        _Unit((0, NOTHING_CHANGED)),
        refusal="append refused: bus timeout",
        start_by=NOW + timedelta(seconds=200),
        meanwhile=advance_meanwhile,
        while_writing=advance_while_writing,
    )
    assert run.placed == []
    assert run.outcome == "release"
    row = run.queue.row("q-a") or {}
    assert row["state"] == "released"
    assert int(row.get("attempts", 0)) == 0


@pytest.mark.parametrize(
    "code",
    [
        "import sys; sys.exit(75)",
        "import time; time.sleep(10)",
    ],
    ids=["exit-75", "timeout"],
)
def test_receipt_first_an_unknown_ledger_outcome_places_the_job(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    code: str,
) -> None:
    append_cmd = shlex.join([sys.executable, "-c", code])
    timeout = 1 if "sleep" in code else 0
    run = _Run(
        monkeypatch,
        tmp_path,
        _Unit((0, NOTHING_CHANGED)),
        append_command=append_cmd,
        append_timeout=timeout,
    )
    assert [line.lane for line in run.placed] == ["q-a"]
    assert run.outcome == "placed"
    row = run.queue.row("q-a") or {}
    assert "reason" not in row


class _Sender:
    """One whole pass of the program that sends queued lines, ``runtime_fill_tick.main``, over the line ``q-a``.

    The store, the running lanes, the runner, the lab command, the clone head and the ledger append are faked. The pass's
    own config, its readers and its launch step are the ones that run.
    """

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        unit: _Unit,
        *,
        host: str = "lab-a",
        with_clone_folder: bool = True,
        brief: str = BRIEF,
        now: datetime = NOW,
        earlier: Mapping[str, str] | None = None,
        documents: Mapping[str, dict[str, object]] | None = None,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        self.unit = unit
        self.rows: list[str] = []
        self.heads: list[str] = []
        self.clones = tmp_path / "clones"
        self.clones.mkdir()
        lab = _Lab(tmp_path, running=29)
        lab.store = InMemoryFloorStateStore()
        lab.queue = HandlerFloorFillWorkQueue(
            store=lab.store, now=lambda: now, lease_ttl_seconds=600
        )
        for lane, document in (earlier or {}).items():
            lab.queue.enqueue_documents({lane: document})
            assert lab.queue.lease(lane, "before")
            assert lab.queue.complete(lane, "before")
        flat = brief.replace("\n", "\\n")
        lab.queue.enqueue_documents(
            {"q-a": f"q-a\t{TICKET}\tomnimarket\tlab\t-\t{flat}\tsonnet"}
        )
        lab.queue.put_document(fill.SETTINGS_KEY, _settings().model_dump_json())
        self.lab = lab
        store = InMemoryOverlayStore()
        monkeypatch.setattr(
            customer_path_settings, "declared_store_from_inputs", lambda *_: store
        )
        _write(store, "lane_queue_read_first", {"host": host})
        _write(store, "rsd_version", {"split_enabled": True})
        for overlay, document in (documents or {}).items():
            _write(store, overlay, document)
        monkeypatch.setattr(
            fill,
            "read_queue_limits",
            lambda *_, **__: ModelLaneQueueLimits(max_parallel=1),
        )
        monkeypatch.setattr(fill, "clone_head", self._head)
        monkeypatch.setattr(fill, "run_unit", unit)
        monkeypatch.setattr(fill, "ledger_appender", lambda *_: self._append)
        given = dict(environ or {})
        if with_clone_folder:
            given["OMNI_HOME"] = str(self.clones)
        self.code = runtime_fill_tick.main(
            [
                "--state-dir",
                str(lab.state),
                "--plans-today-dir",
                str(lab.plans),
                "--min-lanes",
                "30",
                "--max-lanes",
                "40",
            ],
            store=lab.store,
            environ=given,
            read_lanes=lambda since, until: self._lanes(since, until, earlier or {}),
            settle_lanes=lab._settle_lanes,
            make_placer=lab._make_placer,
            now=lambda: now,
        )

    def _lanes(
        self, since: datetime, until: datetime, earlier: Mapping[str, str]
    ) -> fill.ModelLaneRows:
        """The running lanes, and the earlier jobs' lanes as claimed, so their done lines are not sent again."""
        rows = self.lab._read_lanes(since, until)
        return rows._replace(claimed=rows.claimed | frozenset(earlier))

    def _head(self, registry_root: str, _repo: str, _limit: int) -> str:
        self.heads.append(registry_root)
        return HEAD

    def _append(self, rows: str, _request_id: str) -> str:
        self.rows.extend(rows.splitlines())
        return ""

    def state(self) -> str:
        return str((self.lab.queue.row("q-a") or {}).get("state"))


def test_nothing_changed_starts_no_job_through_the_sender(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sent = _Sender(monkeypatch, tmp_path, _Unit((0, NOTHING_CHANGED)))
    assert sent.code == 0
    assert sent.lab.sent == []
    assert sent.state() == "done"
    (row,) = [r for r in sent.rows if "state=already-met" in r]
    assert f"lane=q-a | state=already-met | ticket={TICKET}" in row
    (argv,) = sent.unit.sent
    # The reading runs under the running interpreter and reads the clones under OMNI_HOME, not the state directory.
    assert argv[0] == sys.executable
    assert argv[argv.index("--omnibase-path") + 1] == str(sent.clones)
    assert sent.heads == [str(sent.clones)]
