# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Render the fill pod and admit runners from measured settings (OMN-28829)."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from io import StringIO
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.handlers.handler_packaged_contract_loader import (
    load_packaged_contract_section,
)
from omnimarket.handlers.operating_limits import LimitsUnreadError
from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore
from omnimarket.models.overlay_store import document_digest
from omnimarket.nodes.node_lane_fill_tick_effect import runtime_pass_memory
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from omnimarket.nodes.node_runtime_resources_render_compute import runtime_render
from omnimarket.nodes.node_runtime_resources_render_compute.handlers.handler_runtime_resources_render import (
    HandlerRuntimeResourcesRender,
)
from tests.helpers.operating_limits import QUEUE_ROOM_LIMITS, LimitsStore
from tests.nodes.node_lane_fill_tick_effect.test_fill_tick_rows_limit_fence_omn19998 import (
    _line,
    _Pass,
)
from tests.nodes.node_lane_fill_tick_effect.test_pass_memory_omn28003 import (
    MIB,
    _cgroup,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build, contract

pytestmark = pytest.mark.unit

OVERLAY = "runtime_resources"
NODE = "node_lane_fill_tick_effect"
KEY = f"lab.{NODE}.fill-tick.limits.memory"
POD_LIMITS = {"runner_mib": 384, "reserve_mib": 256, "max_runners": 5}


def _manifest() -> str:
    """The fill-tick CronJob's shape: every quantity of both containers is a placeholder."""

    def container(name: str) -> dict[str, Any]:
        return {
            "name": name,
            "resources": {
                bound: {
                    r: f"${{runtime_resources.{name}.{bound}.{r}}}"
                    for r in ("cpu", "memory")
                }
                for bound in ("requests", "limits")
            },
        }

    pod = {
        "initContainers": [container("prepare")],
        "containers": [container("fill-tick")],
    }
    return yaml.safe_dump(
        {
            "apiVersion": "batch/v1",
            "kind": "CronJob",
            "metadata": {
                "name": "fill-tick",
                "annotations": {
                    "omninode/runtime-resources-node": f"omnimarket.nodes.{NODE}"
                },
            },
            "spec": {"jobTemplate": {"spec": {"template": {"spec": pod}}}},
        }
    )


def _store(document: dict[str, Any], **records: dict[str, Any]) -> InMemoryOverlayStore:
    store = InMemoryOverlayStore()
    now = datetime.now(UTC).isoformat()
    for overlay, value in {OVERLAY: document, **records}.items():
        asyncio.run(
            store.write_version(
                {
                    "overlay_id": overlay,
                    "revision": 1,
                    "heartbeat_at": now,
                    "document": value,
                    "digest": document_digest(value),
                    "source_ref": "test",
                    "loaded_by": "test",
                    "loaded_at": now,
                }
            )
        )
    return store


def _fill_tick_limit_memory(store: InMemoryOverlayStore) -> str:
    request = runtime_render.build_request(_manifest(), "lab", environ={}, store=store)
    rendered = yaml.safe_load(HandlerRuntimeResourcesRender().handle(request).manifest)
    pod = rendered["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    return str(pod["containers"][0]["resources"]["limits"]["memory"])


def _row(quantity: str) -> dict[str, Any]:
    return {"lab": {NODE: {"fill-tick": {"limits": {"memory": quantity}}}}}


def test_render_runtime_resources_yields_the_contract_default_with_no_store_key() -> (
    None
):
    # The prepare container still has a default. Only the fill container needs a stored limit.
    request = runtime_render.build_request(
        _manifest(), "lab", environ={}, store=_store(_row("5Gi"))
    )
    rendered = yaml.safe_load(HandlerRuntimeResourcesRender().handle(request).manifest)
    pod = rendered["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    prepare = request.defaults[f"omnimarket.nodes.{NODE}"].containers["prepare"]
    assert (
        pod["initContainers"][0]["resources"]["limits"]["memory"]
        == prepare.limits.memory
    )


def test_render_runtime_resources_yields_the_store_value_when_it_holds_the_key() -> (
    None
):
    assert _fill_tick_limit_memory(_store(_row("5Gi"))) == "5Gi"


@pytest.mark.parametrize(
    "document",
    [
        None,
        {},
        {"other": _row("5Gi")["lab"]},
        {"lab": {NODE: {"fill-tick": {"limits": {"cpu": "1"}}}}},
    ],
    ids=["missing-record", "empty-record", "other-environment", "missing-memory"],
)
def test_fill_pod_limits_from_store_names_unread_memory(
    document: dict[str, Any] | None,
) -> None:
    store = InMemoryOverlayStore() if document is None else _store(document)
    with pytest.raises(LimitsUnreadError) as caught:
        _fill_tick_limit_memory(store)
    assert caught.value.record == OVERLAY
    assert KEY in caught.value.keys


@pytest.mark.parametrize("quantity", ["5Gi", "7152Mi"])
def test_fill_pod_limits_from_store_renders_the_stored_quantity(
    operating_limits_store: LimitsStore,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    quantity: str,
) -> None:
    operating_limits_store.records[OVERLAY] = _row(quantity)
    monkeypatch.setattr("sys.stdin", StringIO(_manifest()))
    assert runtime_render.main(["--environment", "lab"]) == 0
    output = capsys.readouterr()
    pod = yaml.safe_load(output.out)["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    assert pod["containers"][0]["resources"]["limits"]["memory"] == quantity
    assert "filled=8 " in output.err


@pytest.mark.parametrize("record", [None, _row("lots"), ConnectionRefusedError()])
def test_fill_pod_limits_from_store_writes_nothing_on_refusal(
    operating_limits_store: LimitsStore,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    record: object,
) -> None:
    operating_limits_store.records[OVERLAY] = record
    monkeypatch.setattr("sys.stdin", StringIO(_manifest()))
    assert runtime_render.main(["--environment", "lab"]) == 1
    output = capsys.readouterr()
    assert not output.out
    assert f"LIMITS_UNREAD: record={OVERLAY} keys={KEY}" in output.err


def test_fill_pod_limits_from_store_requires_a_declared_store(
    operating_limits_store: LimitsStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The shared fixture provides a store even for empty inputs. Simulate an undeclared
    # store and check that the explicit environment cannot inherit the process record.
    monkeypatch.setattr(runtime_render, "declared_store_from_inputs", lambda *_: None)
    operating_limits_store.records[OVERLAY] = _row("5Gi")
    with pytest.raises(LimitsUnreadError) as caught:
        runtime_render.build_request(_manifest(), "lab", environ={})
    assert caught.value.keys == (KEY,)


@pytest.mark.parametrize(
    ("memory", "changed", "expected"),
    [
        ("2048Mi", {}, 4),
        ("1280Mi", {}, 2),
        ("2048Mi", {"runner_mib": 512}, 3),
        ("2048Mi", {"reserve_mib": 1024}, 2),
        ("2048Mi", {"max_runners": 1}, 1),
        ("2048Mi", {"max_runners": 3}, 3),
        ("2048Mi", {"reserve_mib": 2048}, 0),
    ],
)
def test_fill_pod_limits_from_store_bounds_placement(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    memory: str,
    changed: dict[str, int],
    expected: int,
) -> None:
    monkeypatch.setenv("ONEX_UMBRELLA_TICKETS", "OMN-28829")
    limits = {**POD_LIMITS, **changed}
    # Runner residency spans waves, even when only two placements can start together.
    store = _store(
        _row(memory),
        lane_queue_limits={"max_parallel": 2},
        lane_queue_room_limits=QUEUE_ROOM_LIMITS,
        fill_pod_limits=limits,
    )
    # Use the rendered container limit as the cgroup ceiling. Of 400 MiB, 144 MiB is inactive file cache.
    rendered = _fill_tick_limit_memory(store)
    cgroup = _cgroup(
        tmp_path / "cgroup",
        limit=str(int(rendered.removesuffix("Mi")) * MIB),
        used_mib=400,
        file_mib=144,
    )
    section = load_packaged_contract_section(NODE, "pass_memory")
    assert isinstance(section, dict)
    assert POD_LIMITS.keys().isdisjoint(section)
    monkeypatch.setattr(
        runtime_pass_memory,
        "load_packaged_contract_section",
        lambda _node, _section: {**section, "cgroup_dir": str(cgroup)},
    )
    lab = _Pass(tmp_path, "".join(_line(f"q-{n}", n) for n in range(1, 6)))
    assert lab.run(store) == 0
    assert len(lab.sent) == expected
    assert lab.peak <= 2
    stages = capsys.readouterr().err
    assert f"placement-start room={expected} fit={expected}" in stages
    assert f"memory_limit_bytes={int(memory.removesuffix('Mi')) * MIB}" in stages
    for key, value in limits.items():
        assert f"{key}={value}" in stages


def test_fill_pod_limits_from_store_keeps_the_count_on_an_unbounded_host(
    tmp_path: Path,
) -> None:
    cgroup = _cgroup(tmp_path / "host", limit="max", used_mib=400)
    store = _store({}, fill_pod_limits=POD_LIMITS)
    settings = runtime_pass_memory.pass_memory_settings(store)
    on_host = settings.model_copy(update={"cgroup_dir": str(cgroup)})
    assert runtime_pass_memory.runners_that_fit(on_host) == POD_LIMITS["max_runners"]


@pytest.mark.parametrize(
    ("document", "key"),
    [
        (None, "max_runners"),
        *[
            ({k: v for k, v in POD_LIMITS.items() if k != key}, key)
            for key in POD_LIMITS
        ],
        ({**POD_LIMITS, "runner_mib": 0}, "runner_mib"),
        ({**POD_LIMITS, "reserve_mib": -1}, "reserve_mib"),
        ({**POD_LIMITS, "max_runners": 0}, "max_runners"),
        ({**POD_LIMITS, "max_runners": True}, "max_runners"),
    ],
)
def test_fill_pod_limits_from_store_refuses_before_leasing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    document: dict[str, Any] | None,
    key: str,
) -> None:
    monkeypatch.setenv("ONEX_UMBRELLA_TICKETS", "OMN-28829")
    records = {} if document is None else {"fill_pod_limits": document}
    # No queue room record either: a pass that can read neither names the pod's budget.
    store = _store(_row("5Gi"), lane_queue_limits={"max_parallel": 5}, **records)
    lab = _Pass(tmp_path, _line("q-1", 1))
    assert lab.run(store) == 69
    detail = lab.kept()["refusal"]["detail"]
    assert "LIMITS_UNREAD: record=fill_pod_limits" in detail
    assert key in detail
    assert lab.sent == []
    assert lab.queue.row("q-1") is None


def _request(
    key: str, value: Any, overlay: str = OVERLAY
) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": overlay, "key": key, "value": value, "actor": ACTOR}
    )


async def test_fill_pod_limits_from_store_validates_the_whole_runner_budget() -> None:
    handler, bus, _ = build({})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(
            _request("document", {"max_runners": 1}, "fill_pod_limits")
        )
    assert bus.published == []
    await handler.handle(_request("document", POD_LIMITS, "fill_pod_limits"))
    stored = [json.loads(v) for _topic, _key, v in bus.published]
    record = next(row for row in stored if row.get("overlay_id") == "fill_pod_limits")
    assert record["document"] == POD_LIMITS


def test_store_row_is_a_declared_setting() -> None:
    keys = {
        row["key"]
        for row in contract()["settable_settings"]
        if row["overlay_id"] == OVERLAY
    }
    assert "{environment}.{node}.{container}.limits.memory" in keys


async def test_store_row_accepts_a_well_formed_quantity_at_the_set() -> None:
    handler, bus, _ = build({})
    await handler.handle(_request("document", _row("5Gi")))
    stored = [json.loads(v) for _topic, _key, v in bus.published]
    record = next(row for row in stored if row.get("overlay_id") == OVERLAY)
    assert record["document"] == _row("5Gi")


@pytest.mark.parametrize(
    "document",
    [
        _row("lots"),
        _row("4GiB"),
        _row(""),
        {"lab": {NODE: {"fill-tick": {"limits": {"cpu": "one"}}}}},
        {"lab": {NODE: {"fill-tick": {"requests": {"cpu": "1Gi"}}}}},
    ],
    ids=["word", "bad-unit", "empty", "cpu-word", "cpu-memory-unit"],
)
async def test_store_row_refuses_a_malformed_quantity_at_the_set(
    document: dict[str, Any],
) -> None:
    handler, bus, _ = build({})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(_request("document", document))
    assert bus.published == []
