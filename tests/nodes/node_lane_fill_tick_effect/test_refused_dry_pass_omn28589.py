# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A refused dry pass of the fill tick sends nothing and changes no queue document (OMN-28589).

Every pass here runs ``main`` with recording stand-ins for the places a pass writes: the ledger append command, the
queue's store and the alarm delivery. The same refused pass without ``--dry-run`` reaches them, so an empty record
means the dry pass wrote nothing.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryOutcome,
    ModelLabAlarmDeliveryRequest,
    ModelLabAlarmDeliveryResult,
)
from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.runtime_lane_queue_fill import (
    SETTINGS_KEY,
    ModelLaneRows,
    load_queue_config,
)
from omnimarket.nodes.node_lane_fill_tick_effect.handlers.handler_waiting_report import (
    HandlerWaitingReport,
)
from omnimarket.nodes.node_lane_fill_tick_effect.models.model_lane_fill_tick import (
    EnumLaneFillRefusal,
    ModelLaneFillRefusal,
    ModelLaneFillTickResult,
)
from omnimarket.nodes.node_lane_fill_tick_effect.runtime_fill_tick import main
from omnimarket.nodes.node_lane_fill_tick_effect.runtime_waiting_report import (
    WaitingReport,
)
from tests.nodes.node_lane_fill_tick_effect.test_fill_tick_waiting_report_omn28116 import (
    PARENT,
    _Ledger,
    _p0,
)
from tests.nodes.node_lane_fill_tick_effect.test_lane_fill_tick import (
    T0,
    _Lab,
    _settings,
)

pytestmark = pytest.mark.unit

#: The queue-store key of the waiting report's own document ends with this.
REPORT_DOCUMENT = "@waiting-report"
_GOOD = _settings().model_copy(update={"place_flags": ("--parent", PARENT)})


class _Store(InMemoryFloorStateStore):
    """The queue's store, noting every write and every read of the report's document."""

    def __init__(self) -> None:
        super().__init__()
        self.writes: list[str] = []
        self.report_reads: list[str] = []

    def load(self, key: str) -> Any:
        if key.endswith(REPORT_DOCUMENT):
            self.report_reads.append(key)
        return super().load(key)

    def compare_and_set(
        self, key: str, expected_version: int, new_version: int, payload: str
    ) -> bool:
        self.writes.append(key)
        return super().compare_and_set(key, expected_version, new_version, payload)


def _queue(store: _Store) -> HandlerFloorFillWorkQueue:
    return HandlerFloorFillWorkQueue(store=store, now=lambda: T0, lease_ttl_seconds=600)


class _Alarms:
    def __init__(self) -> None:
        self.requests: list[ModelLabAlarmDeliveryRequest] = []

    def __call__(
        self, request: ModelLabAlarmDeliveryRequest
    ) -> ModelLabAlarmDeliveryResult:
        self.requests.append(request)
        return ModelLabAlarmDeliveryResult(
            correlation_id=request.correlation_id,
            condition=request.condition,
            outcome=EnumDeliveryOutcome.DELIVERED,
            deliveries=(),
            cleared=(),
            retried=(),
            state_kept=True,
        )


@dataclass(frozen=True)
class _Case:
    """One way a pass is refused, and whether the same pass without ``--dry-run`` sends the parent a message."""

    sends: bool
    settings: bool = True
    bad_settings: bool = False
    unreadable: bool = False
    no_runner: bool = False
    raises: bool = False
    floor: int = 30
    missing_directory: bool = False


#: Every way ``main`` refuses a pass, by the kind it refuses with. A dry pass stops before it leases, so no pass
#: through ``main`` is dry and ``line-refused``; that kind is covered at the report.
CASES: dict[EnumLaneFillRefusal, tuple[_Case, ...]] = {
    EnumLaneFillRefusal.BAD_BOUNDS: (_Case(sends=False, floor=50),),
    EnumLaneFillRefusal.DIRECTORY_MISSING: (
        _Case(sends=False, missing_directory=True),
    ),
    # With no settings there is no parent lane to send to.
    EnumLaneFillRefusal.SETTINGS_ABSENT: (_Case(sends=False, settings=False),),
    EnumLaneFillRefusal.LANES_UNREADABLE: (_Case(sends=True, unreadable=True),),
    EnumLaneFillRefusal.RUNNER_ABSENT: (_Case(sends=True, no_runner=True),),
    EnumLaneFillRefusal.STORE_UNAVAILABLE: (
        _Case(sends=False, bad_settings=True),
        # An error raised in the pass.
        _Case(sends=True, raises=True),
    ),
    EnumLaneFillRefusal.LINE_REFUSED: (),
}

_RUNS = [
    pytest.param(kind, case, id=f"{kind.value}-{index}")
    for kind, cases in CASES.items()
    for index, case in enumerate(cases)
]


@dataclass
class _Done:
    code: int
    result: ModelLaneFillTickResult
    messages: list[str]
    appended: bool
    writes: list[str]
    alarms: list[ModelLabAlarmDeliveryRequest]


def _run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    case: _Case,
    *,
    dry: bool,
    passes: int = 1,
) -> _Done:
    lab = _Lab(tmp_path, unreadable=case.unreadable, no_runner=case.no_runner)
    ledger, alarms, store = _Ledger(tmp_path), _Alarms(), _Store()
    lab.store, lab.queue = store, _queue(store)
    lab.queue.enqueue_documents({"q-1": "q-1\tOMN-1\tomnimarket\tproves: AC1"})
    if case.settings:
        text = "{}" if case.bad_settings else _GOOD.model_dump_json()
        lab.queue.put_document(SETTINGS_KEY, text)
    _p0(lab, "q-1", waited_s=4500)

    def read_lanes(since: Any, until: Any, /) -> ModelLaneRows:
        if case.raises:
            raise RuntimeError("the pass broke")
        return lab._read_lanes(since, until)

    said: list[ModelLaneFillTickResult] = []
    real_line = ModelLaneFillTickResult.tick_line

    def tick_line(result: ModelLaneFillTickResult) -> str:
        said.append(result)
        return real_line(result)

    monkeypatch.setattr(ModelLaneFillTickResult, "tick_line", tick_line)
    store.writes.clear()
    argv = [
        "--state-dir",
        str(tmp_path / "nope" if case.missing_directory else lab.state),
        "--plans-today-dir",
        str(lab.plans),
        "--min-lanes",
        str(case.floor),
        "--max-lanes",
        "40",
        *(["--dry-run"] if dry else []),
    ]
    code = 0
    for _ in range(passes):
        code = main(
            argv,
            store=store,
            environ=ledger.env(),
            read_lanes=read_lanes,
            settle_lanes=lab._settle_lanes,
            make_placer=lab._make_placer,
            now=lambda: T0,
            deliver_alarm=alarms,
            read_job_history=lambda *_: (),
            read_notices=lambda *_: (),
        )
    return _Done(
        code,
        said[-1],
        ledger.messages(),
        ledger.log.exists(),
        store.writes,
        alarms.requests,
    )


def test_every_refusal_kind_has_a_case() -> None:
    assert set(CASES) == set(EnumLaneFillRefusal)


@pytest.mark.parametrize(("kind", "case"), _RUNS)
def test_refused_dry_pass_writes_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    kind: EnumLaneFillRefusal,
    case: _Case,
) -> None:
    done = _run(tmp_path, monkeypatch, case, dry=True, passes=2)
    assert done.result.refusal is not None
    assert done.result.refusal.kind is kind
    assert done.result.dry_run is True
    assert done.code != 0
    assert (done.appended, done.writes, done.alarms) == (False, [], [])


@pytest.mark.parametrize(("kind", "case"), _RUNS)
def test_the_same_refusal_without_the_dry_flag_reports_as_today(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    kind: EnumLaneFillRefusal,
    case: _Case,
) -> None:
    done = _run(tmp_path, monkeypatch, case, dry=False)
    assert done.result.refusal is not None
    assert done.result.refusal.kind is kind
    assert done.result.dry_run is False
    assert bool(done.messages) is case.sends
    assert any(k.endswith(REPORT_DOCUMENT) for k in done.writes) is case.sends


def test_the_refused_pass_without_the_dry_flag_reaches_all_three_sinks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (case,) = CASES[EnumLaneFillRefusal.RUNNER_ABSENT]
    done = _run(tmp_path, monkeypatch, case, dry=False, passes=2)
    assert done.messages
    assert done.writes
    assert done.alarms


@pytest.mark.parametrize("empty", [False, True], ids=["healthy", "empty-queue"])
def test_a_dry_pass_that_is_not_refused_writes_nothing(
    tmp_path: Path, empty: bool
) -> None:
    lab, ledger, alarms, store = (
        _Lab(tmp_path),
        _Ledger(tmp_path),
        _Alarms(),
        _Store(),
    )
    queue = _queue(store)
    if not empty:
        queue.enqueue_documents({"q-1": "q-1\tOMN-1\tomnimarket\tfix"})
    queue.put_document(SETTINGS_KEY, _GOOD.model_dump_json())
    store.writes.clear()
    code = main(
        [
            "--state-dir",
            str(lab.state),
            "--plans-today-dir",
            str(lab.plans),
            "--min-lanes",
            "30",
            "--max-lanes",
            "40",
            "--dry-run",
        ],
        store=store,
        environ=ledger.env(),
        read_lanes=lab._read_lanes,
        settle_lanes=lab._settle_lanes,
        make_placer=lab._make_placer,
        now=lambda: T0,
        deliver_alarm=alarms,
    )
    assert code == 0
    assert (ledger.log.exists(), store.writes, alarms.requests) == (False, [], [])


_READ = """\
print('{"status": "ok", "truncated": false, "rows": []}')
"""


def test_refused_dry_pass_writes_nothing_with_the_real_lane_row_read(
    tmp_path: Path,
) -> None:
    """The lane-row read keeps a digest of each sealed slot in the queue's store; a dry pass keeps none."""
    lab, ledger = _Lab(tmp_path, no_runner=True), _Ledger(tmp_path)
    read = tmp_path / "read.py"
    read.write_text(_READ, encoding="utf-8")
    env = {**ledger.env(), "ONEX_LEDGER_BUS_READ_COMMAND": f"{sys.executable} {read}"}
    written: dict[bool, list[str]] = {}
    for dry in (True, False):
        store = _Store()
        _queue(store).put_document(SETTINGS_KEY, _GOOD.model_dump_json())
        store.writes.clear()
        code = main(
            [
                "--state-dir",
                str(lab.state),
                "--plans-today-dir",
                str(lab.plans),
                "--min-lanes",
                "30",
                "--max-lanes",
                "40",
                *(["--dry-run"] if dry else []),
            ],
            store=store,
            environ=env,
            settle_lanes=lab._settle_lanes,
            make_placer=lab._make_placer,
            now=lambda: T0,
            deliver_alarm=_Alarms(),
            read_job_history=lambda *_: (),
            read_notices=lambda *_: (),
        )
        assert code == 69
        written[dry] = store.writes
    assert written[True] == []
    assert written[False]


def _report(
    tmp_path: Path, store: _Store, ledger: _Ledger, **flags: bool
) -> WaitingReport:
    queue = _queue(store)
    queue.enqueue_documents({"q-1": "q-1\tOMN-1\tomnimarket\tpriority: P0"})
    queue.put_document(SETTINGS_KEY, _GOOD.model_dump_json())
    store.writes.clear()
    store.report_reads.clear()
    return WaitingReport(
        queue,
        load_queue_config(str(tmp_path)),
        ledger.env(),
        lambda: T0,
        T0,
        0,
        decision=HandlerWaitingReport(),
        **flags,
    )


def _contradiction(kind: EnumLaneFillRefusal) -> ModelLaneFillTickResult:
    return ModelLaneFillTickResult(
        min_lanes=30,
        ceiling=40,
        running=0,
        room=0,
        leased=0,
        placed=0,
        pending=0,
        refusal=ModelLaneFillRefusal(kind=kind, detail="said without the flag"),
        dry_run=False,
    )


@pytest.mark.parametrize("kind", list(EnumLaneFillRefusal), ids=str)
def test_report_reads_the_request_and_not_only_the_result(
    tmp_path: Path, kind: EnumLaneFillRefusal
) -> None:
    store, ledger = _Store(), _Ledger(tmp_path)
    report = _report(tmp_path, store, ledger, dry_run=True)
    result = _contradiction(kind)
    assert report(result) == result
    assert (store.report_reads, store.writes, ledger.log.exists()) == ([], [], False)


def test_report_reads_the_request_of_a_real_pass_and_sends(tmp_path: Path) -> None:
    store, ledger = _Store(), _Ledger(tmp_path)
    report = _report(tmp_path, store, ledger, dry_run=False)
    result = report(_contradiction(EnumLaneFillRefusal.RUNNER_ABSENT))
    assert result.waiting_report == ("q-1",)
    assert store.report_reads
    assert ledger.messages()


@pytest.mark.parametrize(
    "forgetful",
    [EnumLaneFillRefusal.RUNNER_ABSENT, EnumLaneFillRefusal.STORE_UNAVAILABLE],
    ids=str,
)
def test_report_reads_the_request_when_a_refusal_forgets_the_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, forgetful: EnumLaneFillRefusal
) -> None:
    # Where every refusal comes from one builder, make it forget the flag; before there was one, they all did.
    builder: Callable[..., ModelLaneFillTickResult] | None = getattr(
        ModelLaneFillTickResult, "refused_pass", None
    )
    if builder is not None:

        def forgets(
            cls: type[ModelLaneFillTickResult], *args: Any, **kwargs: Any
        ) -> ModelLaneFillTickResult:
            return builder(*args, **{**kwargs, "dry_run": False})

        monkeypatch.setattr(
            ModelLaneFillTickResult, "refused_pass", classmethod(forgets)
        )
    done = _run(tmp_path, monkeypatch, CASES[forgetful][-1], dry=True)
    assert done.result.dry_run is False
    assert (done.appended, done.writes, done.alarms) == (False, [], [])
