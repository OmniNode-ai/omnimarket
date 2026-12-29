# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-21470 AC10 -- a unit every host refuses only for busy slots, load, swap or a drain waits for a free host."""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from click.testing import CliRunner
from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory
from pydantic import SecretStr

from omnimarket.handlers.delegation_scenario_settings import (
    SecretStoreSettingsReader,
)
from omnimarket.lab_work import cli
from omnimarket.lab_work.bus import LabWorkCaller, load_lab_work_topics
from omnimarket.models.overlay_keys import ModelLabHostRow, ModelLabHostsTable
from omnimarket.nodes.node_lab_placement_compute.handlers import HandlerLabPoolPlace
from omnimarket.nodes.node_lab_placement_compute.models import (
    EnumRefusalReason,
    ModelLabPoolPlaceRequest,
    ModelPlacement,
)
from omnimarket.nodes.node_lab_work_unit_effect import (
    EnumLabWorkUnitStatus,
    ModelHostCapacityAdvertisement,
    ModelLabWorkUnitReceipt,
    ModelLabWorkUnitRequest,
)
from omnimarket.nodes.node_lab_work_unit_effect.protocols.local_host_reader import (
    CLONE_ROOT_READ_TOOL,
)
from tests.helpers.admit_limits import ADMIT_LIMITS

pytestmark = pytest.mark.unit

SHA = "4c3985a451847571e2cebd06a6edf1940069946e"
HOSTS = ("worker-a", "worker-b")


def _store(monkeypatch: pytest.MonkeyPatch, wait_seconds: str | None) -> list[str]:
    """The admission limits, and a settings store that holds the unit wait bound when one is given."""
    read: list[str] = []

    async def stored(_: object, folder: str, key: str) -> SecretStr | None:
        read.append(f"{folder}{key}")
        return None if wait_seconds is None else SecretStr(wait_seconds)

    monkeypatch.setattr(SecretStoreSettingsReader, "read", stored)
    monkeypatch.setattr(
        "omnimarket.handlers.admit_bars_overlay._snapshot_document",
        lambda: {"admit": dict(ADMIT_LIMITS)},
    )
    return read


def _ad(host: str, **over: object) -> ModelHostCapacityAdvertisement:
    fields: dict[str, object] = {
        "host_name": host,
        "cores": 32,
        "load1": 1.0,
        "mem_available_bytes": 64 * 1024**3,
        "tools": ["git", "uv"],
        "running_units": 0,
        "max_units": 2,
        "advertised_at": datetime.now(UTC),
        "cadence_seconds": 10,
    }
    fields.update(over)
    return ModelHostCapacityAdvertisement.model_validate(fields)


def _busy(host: str, **over: object) -> ModelHostCapacityAdvertisement:
    return _ad(host, running_units=2, **over)


def _table(**rows: dict[str, object]) -> ModelLabHostsTable:
    return ModelLabHostsTable(
        hosts=tuple(
            ModelLabHostRow.model_validate(
                {"name": name, "target": name, **rows.get(name.replace("-", "_"), {})}
            )
            for name in HOSTS
        )
    )


def _place(*ads: ModelHostCapacityAdvertisement, **request: object) -> ModelPlacement:
    table = request.pop("table", None) or _table()
    return HandlerLabPoolPlace(down_hosts=lambda: ()).handle(
        ModelLabPoolPlaceRequest.model_validate(
            {
                "advertisements": ads,
                "evaluated_at": datetime.now(UTC),
                "table": table,
                **request,
            }
        )
    )


def _run_cli(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    first: tuple[ModelHostCapacityAdvertisement, ...],
    later: tuple[ModelHostCapacityAdvertisement, ...],
    *extra: str,
) -> tuple[int, str, list[str]]:
    """``lab-work run`` on an in-memory bus: ``first`` is heard in the window, ``later`` after it."""
    table = tmp_path / "lab_run_hosts.yaml"
    table.write_text(
        "hosts:\n" + "".join(f"  - name: {n}\n    target: {n}\n" for n in HOSTS),
        encoding="utf-8",
    )
    monkeypatch.setenv("ONEX_LAB_RUN_HOSTS", str(table))
    sent: list[str] = []
    topic = load_lab_work_topics().capacity

    async def publish(
        bus: EventBusInmemory, ads: tuple[ModelHostCapacityAdvertisement, ...]
    ) -> None:
        for ad in ads:
            fresh = ad.model_copy(update={"advertised_at": datetime.now(UTC)})
            await bus.publish(
                topic,
                fresh.host_name.encode(),
                json.dumps(fresh.model_dump(mode="json")).encode(),
            )

    @asynccontextmanager
    async def open_pool(**_: object) -> AsyncIterator[EventBusInmemory]:
        bus = EventBusInmemory(environment="local", group="lab-work-wait-test")
        await bus.start()
        tasks: list[asyncio.Task[None]] = []

        async def collect(
            caller: LabWorkCaller, window_seconds: float
        ) -> list[ModelHostCapacityAdvertisement]:
            await publish(bus, first)

            async def beat() -> None:
                while True:
                    await asyncio.sleep(0.05)
                    await publish(bus, later)

            if later:
                tasks.append(asyncio.create_task(beat()))
            return caller.advertisements()

        monkeypatch.setattr(LabWorkCaller, "collect", collect)
        try:
            yield bus
        finally:
            for task in tasks:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            await bus.close()

    async def dispatch(
        caller: LabWorkCaller, request: ModelLabWorkUnitRequest
    ) -> ModelLabWorkUnitReceipt:
        sent.append(request.target_host)
        return ModelLabWorkUnitReceipt(
            work_unit_id=request.work_unit_id,
            target_host=request.target_host,
            host=request.target_host,
            repo=request.repo,
            commit_sha=request.commit_sha,
            status=EnumLabWorkUnitStatus.COMPLETED,
            exit_code=0,
        )

    monkeypatch.setattr(cli, "open_lab_run_bus", open_pool)
    monkeypatch.setattr(LabWorkCaller, "dispatch", dispatch)
    result = CliRunner().invoke(
        cli.lab_work_group,
        [
            "run",
            "--bus",
            "inmemory",
            "--repo",
            "OmniNode-ai/omnimarket",
            "--sha",
            SHA,
            "--lane",
            "test-lane",
            "--window",
            "0.1",
            *extra,
            "--",
            "uv",
            "run",
            "pytest",
        ],
    )
    return result.exit_code, result.output, sent


def test_every_slot_busy_then_one_free_places_the_unit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _store(monkeypatch, "30")
    code, output, sent = _run_cli(
        monkeypatch,
        tmp_path,
        (_busy("worker-a"), _busy("worker-b")),
        (_busy("worker-a"), _ad("worker-b")),
    )
    assert (code, sent) == (0, ["worker-b"]), output
    assert "waiting up to 30s" in caplog.text


def test_the_bound_passes_and_the_refusal_names_each_host(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _store(monkeypatch, "0.3")
    busy = (_busy("worker-a"), _busy("worker-b"))
    code, output, sent = _run_cli(monkeypatch, tmp_path, busy, busy)
    assert (code, sent) == (cli.EXIT_NO_HOST, []), output
    assert "worker-a: all 2 unit slots busy" in output
    assert "worker-b: all 2 unit slots busy" in output
    assert "waited" in output


def test_no_stored_bound_answers_at_once_and_says_so(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _store(monkeypatch, None)
    code, output, sent = _run_cli(
        monkeypatch,
        tmp_path,
        (_busy("worker-a"), _busy("worker-b")),
        (_ad("worker-a"),),
    )
    assert (code, sent) == (cli.EXIT_NO_HOST, []), output
    assert "LAB_UNIT_WAIT_BOUND_SECONDS" in output


def test_dry_run_does_not_wait(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    read = _store(monkeypatch, "30")
    code, output, _ = _run_cli(
        monkeypatch,
        tmp_path,
        (_busy("worker-a"), _busy("worker-b")),
        (_ad("worker-a"),),
        "--dry-run",
    )
    assert code == cli.EXIT_NO_HOST, output
    assert read == []


_PAGED = "disk-watermark:page"


@pytest.mark.parametrize(
    ("over", "request_fields"),
    [
        pytest.param({"running_units": 2}, {}, id="slots"),
        pytest.param({"load1": 90.0}, {}, id="load"),
        pytest.param({"swap_out_kb_s": 1e9}, {}, id="swap"),
        pytest.param({"cpu_psi_avg60": 99.0, "io_psi_avg60": 1.0}, {}, id="pressure"),
        pytest.param({"capacity_refusal": "slot cap reached"}, {}, id="capacity"),
        pytest.param(
            {"tools": ["git", "uv", "draining-until:2999-01-01T00:00:00Z"]},
            {},
            id="drain",
        ),
    ],
)
def test_a_busy_refusal_is_worth_waiting(
    monkeypatch: pytest.MonkeyPatch,
    over: dict[str, object],
    request_fields: dict[str, object],
) -> None:
    _store(monkeypatch, None)
    placement = _place(
        _ad("worker-a", **over), _ad("worker-b", **over), **request_fields
    )
    assert not placement.placed, placement.describe()
    assert placement.worth_waiting


@pytest.mark.parametrize(
    ("over", "request_fields", "refusal"),
    [
        pytest.param(
            {}, {"need_tools": ("docker",)}, EnumRefusalReason.MISSING_TOOLS, id="tool"
        ),
        pytest.param(
            {"tools": ["git", "uv", _PAGED]},
            {},
            EnumRefusalReason.DISK_WATERMARK,
            id="disk",
        ),
        pytest.param(
            {"tools": ["git", "uv", CLONE_ROOT_READ_TOOL]},
            {"repo": "OmniNode-ai/omnimarket"},
            EnumRefusalReason.CLONE,
            id="clone",
        ),
        pytest.param(
            {},
            {"table": "unavailable"},
            EnumRefusalReason.HOST_TABLE,
            id="host_table",
        ),
    ],
)
def test_a_standing_refusal_answers_at_once_even_when_busy_or_draining(
    monkeypatch: pytest.MonkeyPatch,
    over: dict[str, object],
    request_fields: dict[str, object],
    refusal: EnumRefusalReason,
) -> None:
    _store(monkeypatch, None)
    if request_fields.get("table") == "unavailable":
        off = {"available": False}
        request_fields = {"table": _table(worker_a=off, worker_b=off)}
    for busy in ({}, {"running_units": 2}):
        placement = _place(
            _ad("worker-a", **over, **busy),
            _ad("worker-b", **over, **busy),
            **request_fields,
        )
        assert not placement.worth_waiting, placement.describe()


def test_one_host_that_can_take_the_unit_later_is_waited_for(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _store(monkeypatch, None)
    placement = _place(
        _busy("worker-a"),
        _ad("worker-b"),
        table=_table(worker_b={"available": False}),
    )
    assert placement.worth_waiting, placement.describe()


def test_an_old_advertisement_is_not_waited_for(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _store(monkeypatch, None)
    old = datetime.now(UTC) - timedelta(minutes=5)
    placement = _place(_busy("worker-a", advertised_at=old))
    assert not placement.worth_waiting


@pytest.mark.parametrize("stored", ["0", "-1", "soon"])
def test_an_unusable_stored_bound_answers_at_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, stored: str
) -> None:
    read = _store(monkeypatch, stored)
    busy = (_busy("worker-a"), _busy("worker-b"))
    code, output, sent = _run_cli(monkeypatch, tmp_path, busy, busy)
    assert (code, sent) == (cli.EXIT_NO_HOST, []), output
    assert read == ["/shared/lab_work/LAB_UNIT_WAIT_BOUND_SECONDS"]
    assert "answered at once" in output
