# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The queue step writes through its attempt's fence, and each decision the fence and the admission make is held."""

from __future__ import annotations

import argparse
import importlib
import json
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_floor_fill_orchestrator import (
    runtime_floor_fill_work_queue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    INDEX_KEY,
    LEASE_PREFIX,
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.ports import (
    ProtocolFloorStateBulkReader,
    ProtocolFloorStateStore,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect import (
    runtime_lane_queue_fill as fill,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_queue_step_admission import (
    HandlerQueueStepAdmission,
    queue_argv,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_queue_step_admission import (
    ModelQueueStepAdmission,
    ModelQueueStepAdmissionRequest,
)

pytestmark = pytest.mark.unit

T0 = datetime(2026, 12, 30, 1, 0, tzinfo=UTC)
LATER = T0 + timedelta(hours=1)
RUN = "lane-queue-fill-run"
OTHER_RUN = "lane-queue-fill-next-run"
KEY = LEASE_PREFIX + "a"
NODE = Path(fill.__file__).parent


class _BulkStore(InMemoryFloorStateStore):
    """A store that reads many keys at once and counts how it was read."""

    def __init__(self) -> None:
        super().__init__()
        self.bulk_reads: list[tuple[str, ...]] = []

    def load_many(self, keys: Sequence[str]) -> dict[str, Any]:
        self.bulk_reads.append(tuple(keys))
        read = {key: self.load(key) for key in keys}
        return {key: held for key, held in read.items() if held.payload is not None}


def _config(script: str = "exit 0", timeout: float = 30) -> dict[str, Any]:
    """The queue's settings with a shell line standing for the job reader."""
    return {
        "second_filler": {"job": "fill-tick", "read_argv": ["/bin/sh", "-c", script]},
        "lane_rows": {"timeout_seconds": timeout},
    }


def _env(attempt: int, run: str = RUN) -> dict[str, str]:
    env = {"ONEX_RUN_STEP_KEY": f"{run}/step", "PATH": "/usr/bin:/bin"}
    if attempt:
        env["ONEX_RUN_STEP_ATTEMPT"] = str(attempt)
    return env


def _admit(
    store: ProtocolFloorStateStore,
    verb: str = "queue-plan",
    attempt: int = 1,
    run: str = RUN,
    config: Mapping[str, Any] | None = None,
    extra: Mapping[str, str] | None = None,
) -> ModelQueueStepAdmission:
    return HandlerQueueStepAdmission().handle(
        ModelQueueStepAdmissionRequest(
            verb=verb,
            env={**_env(attempt, run), **(extra or {})},
            config=config or _config(),
            store=store,
        )
    )


def _queue(
    store: ProtocolFloorStateStore,
    verb: str = "queue-plan",
    attempt: int = 1,
    run: str = RUN,
    at: datetime = T0,
) -> HandlerFloorFillWorkQueue:
    return HandlerFloorFillWorkQueue(
        store=_admit(store, verb, attempt, run).store,
        now=lambda: at,
        lease_ttl_seconds=600,
    )


def _row(store: InMemoryFloorStateStore) -> dict[str, Any]:
    payload = store.load(KEY).payload
    assert payload is not None
    row: dict[str, Any] = json.loads(payload)
    return row


def _put(store: InMemoryFloorStateStore, key: str, row: object) -> None:
    version = store.load(key).version
    assert store.compare_and_set(key, version, version + 1, json.dumps(row))


def _stored(**more: object) -> dict[str, object]:
    return {
        "holder": RUN,
        "state": "leased",
        "expires_at": "2026-12-30T01:05:00+00:00",
        **more,
    }


def _marked() -> InMemoryFloorStateStore:
    """A line the first launch attempt leased and marked started."""
    store = InMemoryFloorStateStore()
    marking = _queue(store, "queue-place", 1)
    marking.enqueue(["a"])
    assert marking.lease("a", RUN)
    assert marking.mark_started("a", RUN)
    return store


# The queue step uses the fence.


def _run_step(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    verb: str,
    write: Callable[[HandlerFloorFillWorkQueue, Mapping[str, str]], object],
    *,
    store: InMemoryFloorStateStore | None,
    environ: Mapping[str, str] | None,
) -> int:
    """``run_verb`` as a step runs it; ``write`` stands for the verb's work on the queue the step was given."""

    def answer(
        _args: object,
        _config: object,
        queue: HandlerFloorFillWorkQueue,
        env: Mapping[str, str],
        *_: object,
    ) -> str:
        write(queue, env)
        return "{}"

    monkeypatch.setattr(fill, "_answer", answer)
    # The repository's own settings, with the job read answering "no such job" on a host with no reader.
    config = {**fill.load_queue_config(str(tmp_path)), **_config()}
    monkeypatch.setattr(fill, "load_queue_config", lambda _root: config)
    return fill.run_verb(
        argparse.Namespace(verb=verb, registry_root=str(tmp_path)),
        store=store,
        environ=environ,
    )


@pytest.mark.parametrize("verb", ["queue-plan", "queue-place"])
def test_the_queue_step_of_an_older_attempt_cannot_change_a_newer_line(
    verb: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    store = InMemoryFloorStateStore()
    _put(store, INDEX_KEY, ["a"])
    _put(store, KEY, _stored(run_attempt={"run": RUN, "rank": [2, 2]}))
    before = store.load(KEY)
    answers: list[bool] = []

    code = _run_step(
        monkeypatch,
        tmp_path,
        verb,
        lambda queue, _env: answers.append(queue.complete("a", RUN)),
        store=store,
        environ=_env(1),
    )

    assert code == 0
    assert answers == [False]
    assert store.load(KEY) == before


def test_the_launch_step_is_admitted_as_the_launch_step(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    store = InMemoryFloorStateStore()
    _put(store, INDEX_KEY, ["a"])
    _put(store, KEY, _stored(run_attempt={"run": RUN, "rank": [1, 3]}))
    answers: list[bool] = []

    _run_step(
        monkeypatch,
        tmp_path,
        "queue-place",
        lambda queue, _env: answers.append(queue.complete("a", RUN)),
        store=store,
        environ=_env(1),
    )

    assert answers == [True]
    assert _row(store)["run_attempt"] == {"run": RUN, "rank": [2, 1]}


def test_a_step_given_no_environment_or_store_reads_the_process_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    store = InMemoryFloorStateStore()
    process = _env(4)
    opened: list[Mapping[str, str]] = []
    seen: list[Mapping[str, str]] = []

    def live_store(env: Mapping[str, str]) -> InMemoryFloorStateStore:
        opened.append(env)
        return store

    monkeypatch.setattr(fill, "process_environment", lambda: process)
    monkeypatch.setattr(runtime_floor_fill_work_queue, "live_store", live_store)

    def write(queue: HandlerFloorFillWorkQueue, env: Mapping[str, str]) -> None:
        seen.append(env)
        queue.enqueue(["a"])
        assert queue.lease("a", RUN)

    _run_step(monkeypatch, tmp_path, "queue-plan", write, store=None, environ=None)

    assert opened == [process]
    assert seen == [process]
    assert _row(store)["run_attempt"] == {"run": RUN, "rank": [1, 4]}


def test_a_refused_step_does_none_of_the_verbs_work(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        fill,
        "admit_step",
        lambda request: ModelQueueStepAdmission(store=request.store, refused="no"),
    )
    ran: list[bool] = []

    code = _run_step(
        monkeypatch,
        tmp_path,
        "queue-place",
        lambda *_: ran.append(True),
        store=InMemoryFloorStateStore(),
        environ=_env(1),
    )

    assert code == fill.EXIT_LINE_REFUSED
    assert ran == []
    assert "lane-queue REFUSED no" in capsys.readouterr().err


# What the fence lets through and what it refuses.


def test_a_row_that_is_not_a_lease_is_written_as_given() -> None:
    store = InMemoryFloorStateStore()
    fenced = _admit(store).store

    assert fenced.compare_and_set("workqueue:settings", 0, 1, '{"x": 1}')

    assert store.load("workqueue:settings").payload == '{"x": 1}'


def test_a_newer_attempt_of_another_run_does_not_block_this_run() -> None:
    store = InMemoryFloorStateStore()
    _put(store, KEY, _stored(run_attempt={"run": OTHER_RUN, "rank": [2, 9]}))

    assert _queue(store).complete("a", RUN)


def test_the_attempt_number_is_compared_as_a_number() -> None:
    store = InMemoryFloorStateStore()
    ninth = _queue(store, attempt=9)
    ninth.enqueue(["a"])
    assert ninth.lease("a", RUN)

    assert _queue(store, attempt=10).complete("a", RUN)


def test_an_old_started_row_counts_as_marked_by_the_oldest_attempt() -> None:
    store = InMemoryFloorStateStore()
    _put(store, KEY, _stored(started_at="2026-12-30T01:00:00+00:00"))
    later = _queue(store, "queue-place", 2)

    assert later.clear_started("a", RUN) is False
    assert later.renew("a", RUN)
    assert _row(store)["started_by"] == {"run": RUN, "rank": [0, 0]}


def test_a_renewal_keeps_the_marking_attempt_on_the_started_line() -> None:
    store = _marked()
    later = _queue(store, "queue-place", 2)

    assert later.renew("a", RUN)
    assert _row(store)["started_by"] == {"run": RUN, "rank": [2, 1]}
    assert later.clear_started("a", RUN) is False


def test_the_marking_attempt_still_settles_its_line_after_renewing_it() -> None:
    store = InMemoryFloorStateStore()
    marking = _queue(store, "queue-place", 1)
    marking.enqueue(["a"])
    assert marking.lease("a", RUN)
    assert marking.mark_started("a", RUN)

    assert marking.renew("a", RUN)
    assert marking.clear_started("a", RUN)


def test_a_later_run_that_holds_a_lapsed_started_line_may_release_it() -> None:
    store = _marked()
    next_run = _queue(store, run=OTHER_RUN, at=LATER)

    assert next_run.lease("a", OTHER_RUN)
    assert next_run.release("a", OTHER_RUN, "back")


def test_a_started_line_that_is_no_longer_leased_is_not_held_back() -> None:
    store = InMemoryFloorStateStore()
    _put(
        store,
        KEY,
        _stored(
            state="done",
            started_at="2026-12-30T01:00:00+00:00",
            started_by={"run": RUN, "rank": [2, 1]},
        ),
    )
    fenced = _admit(store, "queue-place", 2).store
    version = store.load(KEY).version

    assert fenced.compare_and_set(KEY, version, version + 1, '{"state": "released"}')


# The store that reads many rows at once.


def test_a_bulk_store_stays_a_bulk_store_and_the_takeover_reads_it_once() -> None:
    store = _BulkStore()
    _put(store, INDEX_KEY, ["a", "b"])
    _put(store, KEY, _stored())

    fenced = _admit(store).store

    assert store.bulk_reads == [(KEY, LEASE_PREFIX + "b")]
    assert isinstance(fenced, ProtocolFloorStateBulkReader)
    assert fenced.load_many([KEY]) == store.load_many([KEY])
    assert _row(store)["run_attempt"] == {"run": RUN, "rank": [1, 1]}


# What the takeover at admission writes, and what it leaves alone.


def test_the_takeover_passes_a_listed_line_that_has_no_lease_row() -> None:
    store = InMemoryFloorStateStore()
    _put(store, INDEX_KEY, ["missing", "a"])
    _put(store, KEY, _stored())

    _admit(store)

    assert _row(store)["run_attempt"] == {"run": RUN, "rank": [1, 1]}
    assert store.load(LEASE_PREFIX + "missing").version == 0


@pytest.mark.parametrize(
    "row",
    [
        _stored(state="done"),
        _stored(holder=OTHER_RUN),
        _stored(started_at="2026-12-30T01:00:00+00:00"),
    ],
    ids=["not-leased", "another-runs", "started"],
)
def test_the_takeover_leaves_the_row_as_written(row: dict[str, object]) -> None:
    store = InMemoryFloorStateStore()
    _put(store, INDEX_KEY, ["a"])
    _put(store, KEY, row)
    before = store.load(KEY)

    _admit(store)

    assert store.load(KEY) == before


# Which steps are admitted, and how the job read is judged.


@pytest.mark.parametrize(
    ("verb", "attempt"), [("queue-load", 1), ("queue-plan", 0), ("queue-load", 0)]
)
def test_only_a_temporal_queue_step_is_fenced_or_refused(
    verb: str, attempt: int
) -> None:
    store = InMemoryFloorStateStore()

    admitted = _admit(store, verb, attempt, config=_config("exit 1"))

    assert admitted.store is store
    assert admitted.refused == ""


def test_a_job_read_that_prints_only_blank_lines_lists_no_job() -> None:
    admitted = _admit(InMemoryFloorStateStore(), config=_config("echo; echo '  '"))

    assert admitted.refused == ""


def test_the_job_read_runs_in_the_steps_environment() -> None:
    admitted = _admit(
        InMemoryFloorStateStore(),
        config=_config('echo "$STEP_ONLY_MARK"'),
        extra={"STEP_ONLY_MARK": "cronjob.batch/fill-tick"},
    )

    assert "exists" in admitted.refused


def test_a_job_read_past_the_declared_time_limit_counts_as_existing() -> None:
    admitted = _admit(
        InMemoryFloorStateStore(), config=_config("exec sleep 20", timeout=0.5)
    )

    assert "is unreadable (TimeoutExpired), counted as existing" in admitted.refused


# What is declared.


def test_the_declared_job_read_names_the_job_and_answers_cleanly_when_absent() -> None:
    declared = yaml.safe_load((NODE / "contract.yaml").read_text(encoding="utf-8"))
    second = declared["lane_queue"]["second_filler"]

    assert second == {
        "job": "lab-mac-jobs/fill-tick",
        "read_argv": [
            "kubectl",
            "get",
            "cronjob",
            "fill-tick",
            "-n",
            "lab-mac-jobs",
            "--ignore-not-found",
            "-o",
            "name",
        ],
    }


def test_the_declared_admission_operation_resolves_to_the_handler() -> None:
    declared = yaml.safe_load((NODE / "contract.yaml").read_text(encoding="utf-8"))
    entry = next(
        each["handler"]
        for each in declared["handler_routing"]["handlers"]
        if each["operation"] == "admit_queue_step"
    )

    handler = getattr(importlib.import_module(entry["module"]), entry["name"])

    assert handler is HandlerQueueStepAdmission


def test_the_schedule_plans_first_and_places_second() -> None:
    root = ("--registry-root", "/root")

    assert queue_argv("py", "mod", "/root") == (
        ("py", "-m", "mod", "queue-plan", *root),
        ("py", "-m", "mod", "queue-place", *root),
    )
