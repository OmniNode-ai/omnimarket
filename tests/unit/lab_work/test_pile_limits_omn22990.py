# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-22990 -- placement refuses a host on its count of tasks in disk wait and on load per processor.

A host can pile up tasks in disk wait while its CPU and I/O pressure stay under their bars. The limits are a record
of their own in the settings store; the values here are a test's own.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.handlers.overlay_store.store_address_check import find_limit_findings
from omnimarket.models.model_admit_bars import (
    ModelAdmitBarsDocument,
    ModelPileBarsDocument,
)
from omnimarket.models.model_host_capacity_advertisement import (
    DISK_WAIT_TOOL_PREFIX,
    ModelHostCapacityAdvertisement,
)
from omnimarket.models.model_host_capacity_probe_request import (
    ModelHostCapacityProbeRequest,
)
from omnimarket.models.overlay_keys import ModelLabHostRow, ModelLabHostsTable
from omnimarket.nodes.node_lab_placement_compute.handlers import (
    HandlerLabPoolPlace,
    load_pile_limits,
)
from omnimarket.nodes.node_lab_placement_compute.handlers.handler_lab_pool_place import (
    PILE_KEYS,
    PILE_OVERLAY_ID,
)
from omnimarket.nodes.node_lab_placement_compute.models import (
    EnumPlacementDecision,
    EnumRefusalReason,
    ModelLabPoolPlaceRequest,
    ModelPlacement,
)
from omnimarket.nodes.node_lab_work_unit_effect.handlers import (
    HandlerHostCapacityAdvertiseEffect,
)
from omnimarket.nodes.node_lab_work_unit_effect.protocols.local_host_reader import (
    LocalHostReader,
)
from tests.helpers.admit_limits import ADMIT_LIMITS, AdmitStore

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("lab_admit_limits")]

NOW = datetime(2026, 12, 30, 4, 39, 0, tzinfo=UTC)
GIB = 1024**3
PILE = {"max_disk_wait_tasks": 150, "max_load_per_core": 4.0}
POOL_PLACE = (
    "omnimarket.nodes.node_lab_placement_compute.handlers.handler_lab_pool_place."
    "resolve_declared_or_lane_store"
)


def _stored(monkeypatch: pytest.MonkeyPatch, document: object) -> None:
    """The settings store answers ``document``; an exception stands for a store that fails."""
    monkeypatch.setattr(
        POOL_PLACE,
        lambda _overlay_id, _environ: (AdmitStore(document, PILE_OVERLAY_ID), False),
    )


@pytest.fixture
def pile_record(monkeypatch: pytest.MonkeyPatch) -> dict[str, object]:
    """The settings store's placement record for one test; a test edits it to change the limits."""
    record: dict[str, object] = {"pile": dict(PILE)}
    _stored(monkeypatch, record)
    return record


def _ad(
    host: str, *, load1: float = 8.0, dwait: tuple[str, ...] = ("3",)
) -> ModelHostCapacityAdvertisement:
    """A host of 80 processors whose CPU and I/O pressures read under their bars, as recorded during the pile."""
    return ModelHostCapacityAdvertisement(
        host_name=host,
        cores=80,
        load1=load1,
        mem_available_bytes=64 * GIB,
        tools=["git", "uv", *(f"{DISK_WAIT_TOOL_PREFIX}{n}" for n in dwait)],
        max_units=16,
        advertised_at=NOW,
        cadence_seconds=10,
        cpu_psi_avg60=36.9,
        io_psi_avg60=39.0,
        swap_out_kb_s=0.0,
    )


def _place(*ads: ModelHostCapacityAdvertisement, **request: object) -> ModelPlacement:
    table = ModelLabHostsTable(
        hosts=tuple(ModelLabHostRow(name=a.host_name, target=a.host_name) for a in ads)
    )
    return HandlerLabPoolPlace(environ={}, down_hosts=lambda: ()).handle(
        ModelLabPoolPlaceRequest(
            advertisements=ads, evaluated_at=NOW, table=table, **request
        )
    )


def test_the_recorded_pile_is_refused_and_the_next_host_takes_the_unit(
    pile_record: dict[str, object],
) -> None:
    piled = _ad("worker-a", load1=855.0, dwait=("924",))
    result = _place(piled, _ad("worker-b", load1=60.0))
    assert result.host_name == "worker-b"
    reason = {v.host_name: v.reason for v in result.verdicts}["worker-a"]
    assert reason == (
        "HOST-PILE-OVER-BAR: 924 tasks in disk wait > 150, 10.69 load/core > 4.00"
    )


def test_tasks_in_disk_wait_alone_refuse_a_host_with_a_low_load(
    pile_record: dict[str, object],
) -> None:
    result = _place(_ad("worker-a", load1=8.0, dwait=("151",)))
    assert result.refusal is EnumRefusalReason.OVER_CAPACITY
    assert result.verdicts[0].reason == (
        "HOST-PILE-OVER-BAR: 151 tasks in disk wait > 150"
    )


def test_load_per_processor_alone_refuses_a_host_whose_pressures_read_under(
    pile_record: dict[str, object],
) -> None:
    result = _place(_ad("worker-a", load1=328.0))
    assert result.verdicts[0].reason == "HOST-PILE-OVER-BAR: 4.10 load/core > 4.00"


def test_a_host_at_each_limit_and_not_over_it_is_admitted(
    pile_record: dict[str, object],
) -> None:
    assert _place(_ad("worker-a", load1=320.0, dwait=("150",))).placed


@pytest.mark.parametrize("record", [None, {}, {"pile": {}}, {"other": 1}])
def test_a_limit_the_store_does_not_hold_is_not_judged(
    record: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stored(monkeypatch, record)
    assert _place(_ad("worker-a", load1=855.0, dwait=("924",))).placed


@pytest.mark.parametrize(
    ("held", "reason"),
    [
        (
            {"max_disk_wait_tasks": 150},
            "HOST-PILE-OVER-BAR: 924 tasks in disk wait > 150",
        ),
        ({"max_load_per_core": 4.0}, "HOST-PILE-OVER-BAR: 10.69 load/core > 4.00"),
    ],
)
def test_one_stored_limit_judges_without_the_other(
    held: dict[str, float], reason: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stored(monkeypatch, {"pile": held})
    result = _place(_ad("worker-a", load1=855.0, dwait=("924",)))
    assert result.verdicts[0].reason == reason


@pytest.mark.parametrize(
    ("document", "named"),
    [
        ({"pile": {"max_disk_wait_tasks": 0}}, ("pile.max_disk_wait_tasks",)),
        ({"pile": {"max_disk_wait_tasks": "many"}}, ("pile.max_disk_wait_tasks",)),
        ({"pile": {"max_load_per_core": -1}}, ("pile.max_load_per_core",)),
        ({"pile": 7}, PILE_KEYS),
    ],
)
def test_an_invalid_stored_limit_refuses_every_host_and_names_the_key(
    document: object, named: tuple[str, ...], monkeypatch: pytest.MonkeyPatch
) -> None:
    _stored(monkeypatch, document)
    result = _place(_ad("worker-a"))
    assert result.refusal is EnumRefusalReason.ADMISSION_LIMITS_UNREAD
    assert f"{PILE_OVERLAY_ID}: " in result.detail
    assert [key for key in PILE_KEYS if key in result.detail] == list(named)


def test_a_store_that_fails_on_the_placement_record_refuses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stored(monkeypatch, ConnectionError("store down"))
    result = _place(_ad("worker-a"))
    assert result.refusal is EnumRefusalReason.ADMISSION_LIMITS_UNREAD
    assert "did not answer" in result.detail


def test_a_store_that_cannot_be_named_refuses_and_names_every_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(_overlay_id: str, _environ: object) -> None:
        raise ValueError("no bus")

    monkeypatch.setattr(POOL_PLACE, broken)
    with pytest.raises(NodeOverlayError, match="could not be read") as err:
        load_pile_limits({})
    assert all(key in str(err.value) for key in PILE_KEYS)


def test_no_declared_store_refuses_and_never_admits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(POOL_PLACE, lambda _overlay_id, _environ: (None, False))
    with pytest.raises(NodeOverlayError, match="no settings store is declared"):
        load_pile_limits({})


@pytest.mark.parametrize(
    ("held", "expected"),
    [(None, None), ({"pile": {"max_disk_wait_tasks": 150}}, 150)],
)
def test_an_injected_store_answers_and_no_other_is_resolved(
    held: object, expected: int | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unresolved(_overlay_id: str, _environ: object) -> None:
        raise AssertionError("no store must be resolved")

    monkeypatch.setattr(POOL_PLACE, unresolved)
    store = AdmitStore(held, PILE_OVERLAY_ID)
    assert load_pile_limits({}, store=store).max_disk_wait_tasks == expected


def test_a_caller_with_its_own_load_bar_is_still_refused_a_piled_host(
    pile_record: dict[str, object],
) -> None:
    result = _place(_ad("worker-a", dwait=("924",)), max_load_per_core=100.0)
    assert result.refusal is EnumRefusalReason.OVER_CAPACITY


def test_a_requested_host_that_is_piled_gives_the_unit_to_another(
    pile_record: dict[str, object],
) -> None:
    result = _place(
        _ad("worker-a", dwait=("924",)), _ad("worker-b"), only_host="worker-a"
    )
    assert (result.host_name, result.replaced_from) == ("worker-b", "worker-a")


def test_a_strictly_requested_piled_host_refuses(
    pile_record: dict[str, object],
) -> None:
    result = _place(
        _ad("worker-a", dwait=("924",)),
        _ad("worker-b"),
        only_host="worker-a",
        strict_host=True,
    )
    assert result.decision is EnumPlacementDecision.REFUSED


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ((), None),
        (("",), None),
        (("many",), None),
        (("-4",), None),
        (("7",), 7),
        (("3", "924"), 924),
        (("924", "x", "3"), 924),
        (("9" * 5000, "7"), 7),
    ],
)
def test_the_advertised_reading_takes_the_largest_count_it_can_read(
    values: tuple[str, ...], expected: int | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stored(monkeypatch, {"pile": {"max_disk_wait_tasks": 1}})
    tools = [f"{DISK_WAIT_TOOL_PREFIX}{v}" for v in values]
    ad = _ad("worker-a", dwait=()).model_copy(update={"tools": ["git", *tools]})
    reason = _place(ad).verdicts[0].reason
    assert reason == (
        "eligible"
        if expected is None
        else f"HOST-PILE-OVER-BAR: {expected} tasks in disk wait > 1"
    )


def test_a_host_that_advertises_no_count_is_not_judged_on_disk_wait(
    pile_record: dict[str, object],
) -> None:
    assert _place(_ad("worker-a", dwait=())).placed


def _proc(root: Path, pid: str, tid: str, state: str, comm: str = "sh") -> None:
    task = root / pid / "task" / tid
    task.mkdir(parents=True)
    (task / "stat").write_text(f"{tid} ({comm}) {state} 1 1\n", encoding="utf-8")


def _count(proc: Path, tmp_path: Path) -> list[str]:
    """The disk-wait pseudo-tools the advertising effect publishes for the process table under ``proc``."""
    ad = HandlerHostCapacityAdvertiseEffect(
        LocalHostReader(),
        run_root=lambda: tmp_path / "runs",
        registry_root=lambda: None,
        watermark=lambda _: (),
        proc_root=proc,
    ).handle(ModelHostCapacityProbeRequest(host_name="probe"))
    return [t for t in ad.tools if t.startswith(DISK_WAIT_TOOL_PREFIX)]


def test_the_count_is_of_threads_in_uninterruptible_sleep(tmp_path: Path) -> None:
    proc = tmp_path / "proc"
    _proc(proc, "10", "10", "D")
    _proc(proc, "10", "11", "D", comm="a) R (b")
    _proc(proc, "20", "20", "S", comm="D")
    _proc(proc, "30", "30", "R")
    (proc / "30" / "task" / "31").mkdir()  # a thread that ended between reads
    (proc / "40").mkdir()  # a process that ended between reads
    _proc(proc, "self", "10", "D")  # a link to a process already counted
    assert _count(proc, tmp_path) == [f"{DISK_WAIT_TOOL_PREFIX}2"]


def test_a_host_with_no_task_in_disk_wait_advertises_zero(tmp_path: Path) -> None:
    _proc(tmp_path / "proc", "10", "10", "S")
    assert _count(tmp_path / "proc", tmp_path) == [f"{DISK_WAIT_TOOL_PREFIX}0"]


@pytest.mark.parametrize("root", ["absent", "empty"])
def test_a_process_table_that_cannot_be_read_advertises_no_count(
    root: str, tmp_path: Path
) -> None:
    (tmp_path / "empty").mkdir()
    assert _count(tmp_path / root, tmp_path) == []


@pytest.mark.parametrize("own_reader", [True, False])
def test_a_handed_in_reading_is_not_mixed_with_this_hosts_count(
    own_reader: bool, tmp_path: Path
) -> None:
    """A reader handed in states the host's whole reading; the handler's own reader reads this host's tasks too."""
    ad = HandlerHostCapacityAdvertiseEffect(
        None if own_reader else LocalHostReader(),
        run_root=lambda: tmp_path / "runs",
        registry_root=lambda: None,
        watermark=lambda _: (),
    ).handle(ModelHostCapacityProbeRequest(host_name="probe"))
    counted = any(tool.startswith(DISK_WAIT_TOOL_PREFIX) for tool in ad.tools)
    assert counted is (own_reader and Path("/proc/self/task").is_dir())


def test_the_writer_takes_the_pile_limits_in_their_own_record_only() -> None:
    assert ModelPileBarsDocument.model_validate({"pile": PILE}).pile.max_load_per_core
    with pytest.raises(ValueError, match="max_disk_wait_tasks"):
        ModelAdmitBarsDocument.model_validate(
            {"admit": {**ADMIT_LIMITS, "max_disk_wait_tasks": 150}}
        )
    with pytest.raises(ValueError, match="max_disk_wait"):
        ModelPileBarsDocument.model_validate({"pile": {"max_disk_wait": 150}})


NODES = Path(__file__).parents[3] / "src" / "omnimarket" / "nodes"


def test_both_limits_can_be_set_and_are_declared_by_the_placement_node() -> None:
    writer = yaml.safe_load(
        (NODES / "node_overlay_setting_set_effect" / "contract.yaml").read_text()
    )
    placement = yaml.safe_load(
        (NODES / "node_lab_placement_compute" / "contract.yaml").read_text()
    )
    entries: list[dict[str, object]] = []
    pending: list[object] = [writer]
    while pending:
        node = pending.pop()
        if isinstance(node, dict):
            if node.get("overlay_id") == PILE_OVERLAY_ID:
                entries.append(node)
            pending.extend(node.values())
        elif isinstance(node, list):
            pending.extend(node)
    assert {e["key"]: e["path"] for e in entries} == {
        "document": "document",
        **{key: key.replace(".", "/") for key in PILE_KEYS},
    }
    assert {e["document_model"] for e in entries} == {
        f"{ModelPileBarsDocument.__module__}:{ModelPileBarsDocument.__name__}"
    }
    assert placement["settings"]["store_overlay"] == PILE_OVERLAY_ID
    assert tuple(placement["settings"]["keys"]) == PILE_KEYS


def test_a_number_written_for_the_disk_wait_limit_is_refused(tmp_path: Path) -> None:
    (tmp_path / "limits.yaml").write_text("max_disk_wait_tasks: 150\n")
    assert [f.line for f in find_limit_findings(tmp_path)] == [1]
