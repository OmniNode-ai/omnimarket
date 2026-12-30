# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A unit stays off a host under a landing lease, and cluster manifest tests go only where kustomize is (OMN-28167).

The placement runs through ``HandlerLabPoolPlace`` with the node contract's rules; the ledger rows are
given by a stand-in source, and the capacity advertisements are written here.

Exemplar: tests/nodes/node_lab_placement_compute/test_pin_refused_hosts_omn27764.py.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from omnimarket.models.model_host_capacity_advertisement import (
    ModelHostCapacityAdvertisement,
)
from omnimarket.models.overlay_keys import ModelLabHostRow, ModelLabHostsTable
from omnimarket.nodes.node_lab_placement_compute.handlers import (
    HandlerLabPoolPlace,
    handler_lab_pool_place,
)
from omnimarket.nodes.node_lab_placement_compute.models import (
    EnumPlacementDecision,
    EnumRefusalReason,
    ModelLabPoolPlaceRequest,
    ModelPlacement,
)
from omnimarket.protocols.protocol_ledger_rows_reader import LedgerReadError

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("lab_admit_limits")]

NOW = datetime(2026, 12, 30, 15, 0, 0, tzinfo=UTC)
GIB = 1024**3
REPO = "OmniNode-ai/omnimarket"
INFRA = "OmniNode-ai/example_infra"
FOLDER_HELD = "test-folder:example_infra:tests/k8s"
#: The handler's own lease source, taken at collection: the suite stands it in for every other test.
OWN_LEASE_SOURCE = getattr(HandlerLabPoolPlace, "_ledger_lease_rows", None)
HOLDER = "landing-lab-omnimarket-L1"
HOLD_ID = f"2026-12-30T14:30:00Z-{HOLDER}"


def _hold(
    host: str = "pool-a",
    *,
    lane: str = HOLDER,
    hold_id: str = HOLD_ID,
    stamp: str = "2026-12-30T14:30:00Z",
    until: str | None = "2026-12-30T16:20:00Z",
    surface: str | None = "a-runtime",
    text: str | None = None,
) -> str:
    cells = [stamp, "HOLD", f"lane={lane}"]
    if hold_id:
        cells.append(f"id={hold_id}")
    cells.append("to=all")
    if surface:
        cells.append(f"surface={surface}")
    if until:
        cells.append(f"until={until}")
    cells.append(
        text
        or f"landing controller lab-pool lease on host {host} for 1 omnimarket PR(s): "
        "omnimarket#1 head 0123456789ab; the controller's prover releases it when the run ends"
    )
    return " | ".join(cells)


def _release(hold_id: str = HOLD_ID, stamp: str = "2026-12-30T14:45:00Z") -> str:
    return f"{stamp} | RELEASE | lane={HOLDER} | re={hold_id} | result=PASS"


def _ad(host: str, *tools: str, max_units: int = 2) -> ModelHostCapacityAdvertisement:
    return ModelHostCapacityAdvertisement(
        host_name=host,
        cores=8,
        load1=0.5,
        mem_available_bytes=40 * GIB,
        tools=["git", "uv", *tools],
        running_units=0,
        max_units=max_units,
        cadence_seconds=10,
        advertised_at=NOW - timedelta(seconds=1),
    )


def _place(
    *ads: ModelHostCapacityAdvertisement,
    rows: Sequence[str] = (),
    **request: Any,
) -> ModelPlacement:
    table = ModelLabHostsTable(
        hosts=tuple(ModelLabHostRow(name=a.host_name, target=a.host_name) for a in ads)
    )
    handler = HandlerLabPoolPlace(
        environ={}, down_hosts=lambda: (), lease_rows=lambda: rows
    )
    return handler.handle(
        ModelLabPoolPlaceRequest(
            advertisements=ads, evaluated_at=NOW, table=table, **request
        )
    )


def _reason(placement: ModelPlacement, host: str) -> str:
    return next(v.reason for v in placement.verdicts if v.host_name == host)


# --- the landing lease -------------------------------------------------------


def test_a_leased_host_is_refused_and_the_unit_goes_elsewhere() -> None:
    # pool-a is the roomier host, so only the lease keeps the unit off it.
    placement = _place(
        _ad("pool-a", max_units=8), _ad("pool-b"), rows=[_hold()], lane="writer"
    )
    assert placement.host_name == "pool-b"
    reason = _reason(placement, "pool-a")
    assert reason.startswith("landing lease:")
    assert HOLDER in reason


def test_a_unit_with_no_lane_is_not_the_holder() -> None:
    placement = _place(_ad("pool-a"), rows=[_hold()])
    assert placement.decision is EnumPlacementDecision.REFUSED


def test_a_holder_row_with_no_lane_cell_still_leases_the_host() -> None:
    row = _hold().replace(f"lane={HOLDER} | ", "")
    placement = _place(_ad("pool-a"), rows=[row])
    assert placement.decision is EnumPlacementDecision.REFUSED


def test_the_holders_own_unit_runs_on_the_leased_host() -> None:
    placement = _place(_ad("pool-a"), rows=[_hold()], lane=HOLDER)
    assert placement.host_name == "pool-a"


@pytest.mark.parametrize("lane", [HOLDER, "proof-lane"])
def test_a_second_lease_on_the_host_keeps_either_holder_off_it(lane: str) -> None:
    other = _hold(lane="proof-lane", hold_id="2026-12-30T14:31:00Z-proof-lane")
    placement = _place(_ad("pool-a"), rows=[_hold(), other], lane=lane)
    assert placement.decision is EnumPlacementDecision.REFUSED


@pytest.mark.parametrize(
    "rows",
    [
        pytest.param([_hold(), _release()], id="released"),
        pytest.param([_hold(), _release(), _release()], id="released-twice"),
        pytest.param([_hold(until="2026-12-30T14:59:00Z")], id="past-until"),
        pytest.param([_hold(stamp="2026-12-30T15:30:00Z")], id="stamped-later"),
        pytest.param([_hold(hold_id="")], id="no-id"),
        pytest.param([_hold(surface=None)], id="no-surface"),
        pytest.param(
            [_hold(text="one isolated slot on host pool-a, not a lease")],
            id="hold-that-is-no-lease",
        ),
        pytest.param([_hold("pool-ab")], id="lease-on-a-longer-name"),
        pytest.param(["", "not a row", "2026-12-30T14:30:00Z | HOLD"], id="garbage"),
    ],
)
def test_a_row_that_is_no_standing_lease_takes_no_host_out(rows: list[str]) -> None:
    placement = _place(_ad("pool-a"), rows=rows, lane="writer")
    assert placement.host_name == "pool-a"


def test_a_lease_with_no_until_stands_until_released() -> None:
    placement = _place(_ad("pool-a"), rows=[_hold(until=None)], lane="writer")
    assert placement.decision is EnumPlacementDecision.REFUSED


def test_a_host_name_at_the_end_of_a_sentence_is_read_without_its_full_stop() -> None:
    row = _hold(text="lab-pool lease on host pool-a.")
    placement = _place(_ad("pool-a"), rows=[row], lane="writer")
    assert placement.decision is EnumPlacementDecision.REFUSED


def test_every_host_leased_reads_over_capacity_so_a_waiting_caller_waits() -> None:
    placement = _place(_ad("pool-a"), rows=[_hold()], lane="writer")
    assert placement.decision is EnumPlacementDecision.REFUSED
    assert placement.refusal is EnumRefusalReason.OVER_CAPACITY


def test_a_requested_host_under_lease_is_given_up_for_another() -> None:
    placement = _place(_ad("pool-a"), _ad("pool-b"), rows=[_hold()], only_host="pool-a")
    assert placement.host_name == "pool-b"
    assert placement.replaced_from == "pool-a"


def test_a_strict_host_under_lease_is_refused() -> None:
    placement = _place(
        _ad("pool-a"),
        _ad("pool-b"),
        rows=[_hold()],
        only_host="pool-a",
        strict_host=True,
    )
    assert placement.decision is EnumPlacementDecision.REFUSED


def test_a_read_only_pinned_unit_still_stays_off_a_leased_host() -> None:
    placement = _place(
        _ad("pool-a"), rows=[_hold()], only_host="pool-a", read_only=True
    )
    assert placement.decision is EnumPlacementDecision.REFUSED


def test_unread_lease_rows_are_said_and_placement_goes_on() -> None:
    def unread() -> Sequence[str]:
        raise LedgerReadError("reader timed out")

    table = ModelLabHostsTable(hosts=(ModelLabHostRow(name="pool-a", target="pool-a"),))
    placement = HandlerLabPoolPlace(
        environ={}, down_hosts=lambda: (), lease_rows=unread
    ).handle(
        ModelLabPoolPlaceRequest(
            advertisements=(_ad("pool-a"),), evaluated_at=NOW, table=table
        )
    )
    assert placement.host_name == "pool-a"
    assert "landing leases could not be read" in placement.detail
    assert "reader timed out" in placement.detail


def _from_the_own_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[ModelPlacement, Path]:
    """Place with the handler's own lease source, over a stand-in reader that records its arguments."""
    seen = tmp_path / "argv"
    interpreter = tmp_path / "python"
    interpreter.write_text(
        f'#!/bin/sh\nprintf "%s\\n" "$@" > "{seen}"\n'
        f"cat <<'ROWS'\n{_hold(until=None)}\nROWS\n",
        encoding="utf-8",
    )
    interpreter.chmod(0o755)
    monkeypatch.setattr(HandlerLabPoolPlace, "_ledger_lease_rows", OWN_LEASE_SOURCE)
    monkeypatch.setattr(
        handler_lab_pool_place, "resolve_lane_overlay_store", lambda _environ: None
    )
    table = ModelLabHostsTable(hosts=(ModelLabHostRow(name="pool-a", target="pool-a"),))
    handler = HandlerLabPoolPlace(
        environ={"ONEX_LEDGER_READER_PYTHON": str(interpreter)},
        down_hosts=lambda: (),
    )
    placement = handler.handle(
        ModelLabPoolPlaceRequest(
            advertisements=(_ad("pool-a"),),
            evaluated_at=NOW,
            table=table,
            max_load_per_core=4.0,
            min_free_bytes=GIB,
        )
    )
    return placement, seen


def test_the_default_source_asks_the_ledger_reader_for_hold_and_release_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The handler's own source runs the reader the node contract names, as far back as the store says."""
    asked: list[str] = []

    def stored(overlay_id: str, *args: Any, **kwargs: Any) -> SimpleNamespace:
        asked.append(overlay_id)
        return SimpleNamespace(hold_window_hours=77)

    monkeypatch.setattr(handler_lab_pool_place, "load_store_setting", stored)
    placement, seen = _from_the_own_source(tmp_path, monkeypatch)
    assert placement.decision is EnumPlacementDecision.REFUSED
    assert asked == ["landing_priority"]
    argv = seen.read_text(encoding="utf-8").split()
    for flag, value in (
        ("--reader", "landing-controller"),
        ("--query", "rows"),
        ("--window-hours", "77"),
    ):
        assert argv[argv.index(flag) + 1] == value
    assert [argv[i + 1] for i, w in enumerate(argv) if w == "--kind"] == [
        "HOLD",
        "RELEASE",
    ]


def test_a_setting_that_cannot_be_loaded_is_said_and_placement_goes_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unloadable(*args: Any, **kwargs: Any) -> SimpleNamespace:
        raise LookupError("no record")

    monkeypatch.setattr(handler_lab_pool_place, "load_store_setting", unloadable)
    placement, seen = _from_the_own_source(tmp_path, monkeypatch)
    assert placement.host_name == "pool-a"
    assert "landing leases could not be read" in placement.detail
    assert "LookupError" in placement.detail
    assert not seen.exists()


# --- kustomize ---------------------------------------------------------------


@pytest.mark.parametrize(
    "command",
    [
        "uv run pytest tests/k8s -q",
        "uv run pytest ./tests/k8s/ -q",
        "uv run pytest tests/k8s/test_render.py::test_one",
        "python -m pytest tests/ci tests/k8s",
        "/venv/bin/pytest tests/k8s",
    ],
)
def test_manifest_tests_go_only_to_a_host_with_kustomize(command: str) -> None:
    placement = _place(
        _ad("pool-a", max_units=8),
        _ad("pool-b", "kustomize"),
        command=tuple(command.split()),
    )
    assert placement.host_name == "pool-b"
    assert "standalone kustomize binary" in _reason(placement, "pool-a")


def test_a_shell_string_naming_the_folder_needs_kustomize() -> None:
    placement = _place(
        _ad("pool-a"), command=("bash", "-c", "cd . && uv run pytest tests/k8s -q")
    )
    assert placement.refusal is EnumRefusalReason.MISSING_TOOLS


@pytest.mark.parametrize(
    "command",
    [
        "uv run pytest tests/ci -q",
        "uv run pytest tests/k8s_extra -q",
        "uv run ruff check tests/k8s",
        "uv run pytest tests/ci --ignore=tests/k8s",
        "uv run pytest tests/ci --ignore tests/k8s",
        "uv run pytest tests/ci --deselect=tests/k8s/test_render.py",
        "uv run pytest --junitxml=tests/k8s.xml tests/ci",
        "uv run python -m tool tests",
        "python3 -c program run --kind tests -- uv run pytest tests/ci",
        "",
    ],
)
def test_a_command_that_runs_no_manifest_test_needs_no_kustomize(command: str) -> None:
    placement = _place(
        _ad("pool-a", FOLDER_HELD), repo=INFRA, command=tuple(command.split())
    )
    assert placement.host_name == "pool-a"


@pytest.mark.parametrize(
    "command",
    [
        "uv run pytest tests -q",
        "uv run pytest tests/ -x",
        "uv run pytest .",
        "uv run pytest -q -k render",
        "uv run pytest --confcutdir=tests -k render",
    ],
)
def test_a_whole_run_of_a_repo_holding_the_folder_needs_kustomize(
    command: str,
) -> None:
    placement = _place(
        _ad("pool-a", FOLDER_HELD, max_units=8),
        _ad("pool-b", "kustomize", FOLDER_HELD),
        repo=INFRA,
        command=tuple(command.split()),
    )
    assert placement.host_name == "pool-b"


@pytest.mark.parametrize(
    "command",
    [
        "uv run pytest tests -q",
        "uv run pytest -q -k render",
    ],
)
def test_a_whole_run_of_a_repo_without_the_folder_needs_no_kustomize(
    command: str,
) -> None:
    # The host reads the folder of another repository, not of this one.
    placement = _place(
        _ad("pool-a", FOLDER_HELD), repo=REPO, command=tuple(command.split())
    )
    assert placement.host_name == "pool-a"


@pytest.mark.parametrize(
    "command",
    [
        "uv run pytest tests --ignore=tests/k8s",
        "uv run pytest tests --ignore tests/k8s/",
    ],
)
def test_a_whole_run_that_leaves_the_folder_out_needs_no_kustomize(
    command: str,
) -> None:
    placement = _place(
        _ad("pool-a", FOLDER_HELD), repo=INFRA, command=tuple(command.split())
    )
    assert placement.host_name == "pool-a"


def test_a_whole_run_of_part_of_the_folder_left_out_still_needs_kustomize() -> None:
    placement = _place(
        _ad("pool-a", FOLDER_HELD),
        repo=INFRA,
        command=("uv", "run", "pytest", "tests", "--ignore=tests/k8s/test_render.py"),
    )
    assert placement.refusal is EnumRefusalReason.MISSING_TOOLS


@pytest.mark.parametrize(
    "command",
    [
        ("uv", "run", "pytest", "tests/ci/../k8s"),
        ("uv", "run", "pytest", "tests//k8s/test_render.py"),
        ("uv", "run", "pytest", "././tests/./k8s"),
        ("uv", "run", "pytest", "/srv/clone/tests/k8s/test_render.py::test_one"),
        ("uv", "run", "pytest", "$PWD/tests/k8s"),
        ("uv", "run", "pytest", "tests/k*"),
        ("uv", "run", "pytest", "/srv/clone/tests"),
        ("bash", "-lc", "cd x && uv run pytest tests/k8s; echo done"),
        ("uv", "run", "pytest", "tests/k8s::test_one"),
        ("uv", "run", "pytest", "-n4", "tests/k8s"),
        ("uv", "run", "pytest", "-n4", "tests/k8s", "tests/ci"),
        ("uv", "run", "pytest", "tests_integration"),
        ("bash", "-c", "uv run pytest tests/k8s -k 'x"),
    ],
)
def test_a_path_spelled_another_way_still_needs_kustomize(
    command: tuple[str, ...],
) -> None:
    placement = _place(
        _ad("pool-a", FOLDER_HELD, max_units=8),
        _ad("pool-b", "kustomize", FOLDER_HELD),
        repo=INFRA,
        command=command,
    )
    assert placement.host_name == "pool-b"


@pytest.mark.parametrize(
    "command",
    [
        ("uv", "run", "pytest", "-k", "test_tests_render"),
        ("uv", "run", "pytest", "--junitxml", "/srv/tests.xml"),
        ("uv", "run", "pytest", "-qk", "tests"),
        ("uv", "run", "pytest", "-m", "not tests"),
        ("uv", "run", "pytest", "--cov", "tests/ci"),
        ("uv", "run", "pytest", "--rootdir", "tests/ci"),
        ("uv", "run", "pytest", "--ignore-glob", "tests/ci/*"),
        ("uv", "run", "pytest", "--deselect", "tests/k8s::test_one"),
        ("uv", "run", "--with", "pytest", "pytest", "tests"),
        ("bash", "-c", "uv run pytest tests/ci && uv run pytest"),
    ],
)
def test_an_option_value_is_not_read_as_a_test_path(
    command: tuple[str, ...],
) -> None:
    placement = _place(
        _ad("pool-a", FOLDER_HELD, max_units=8),
        _ad("pool-b", "kustomize", FOLDER_HELD),
        repo=INFRA,
        command=command,
    )
    assert placement.host_name == "pool-b"


@pytest.mark.parametrize(
    "command",
    [
        ("uv", "run", "pytest", "tests/ci", "-k", "tests/k8s"),
        ("uv", "run", "pytest", "-n4", "-p", "no:randomly", "tests/ci"),
        ("uv", "run", "--with", "pytest", "pytest", "tests/ci"),
        ("uv", "run", "pytest", "tests", "--ignore=$PWD/tests/k8s"),
        ("uv", "run", "pytest", "tests/ci", "-k", "not pytest_k8s"),
        ("bash", "-c", "uv run pytest tests/ci && echo tests/k8s"),
        ("uv", "run", "pytest", "tests/ci", "--junitxml"),
        ("bash", "-c", "uv run pytest tests/ci\necho tests/k8s"),
        ("uv", "run", "pytest", "-k", "not pytest", "tests/ci"),
        ("uv", "run", "pytest", "-k", "pytest", "tests/ci"),
        ("uv", "run", "pytest", "-qk", "tests/k8s", "tests/ci"),
        ("uv", "run", "pytest", "--cov", "--ignore=tests/k8s", "tests"),
        ("uv", "run", "pytest", "test_one.py"),
        ("uv", "run", "pytest", "scripts/test_one.py"),
    ],
)
def test_option_values_and_later_commands_name_no_manifest_test(
    command: tuple[str, ...],
) -> None:
    placement = _place(_ad("pool-a", FOLDER_HELD), repo=INFRA, command=command)
    assert placement.host_name == "pool-a"


# --- the host's side of the reading ------------------------------------------


def test_the_advertiser_probes_kustomize_and_reports_the_clones_holding_the_folder(
    tmp_path: Path,
) -> None:
    from omnimarket.nodes.node_lab_work_unit_effect.handlers.handler_host_capacity_advertise_effect import (
        HandlerHostCapacityAdvertiseEffect,
    )
    from omnimarket.nodes.node_lab_work_unit_effect.models.model_lab_work_unit import (
        ModelHostCapacityProbeRequest,
    )
    from omnimarket.nodes.node_lab_work_unit_effect.protocols.local_host_reader import (
        HostReading,
    )

    for repo, folder in (("example_infra", "tests/k8s"), ("other", "tests/ci")):
        (tmp_path / repo / ".git").mkdir(parents=True)
        (tmp_path / repo / folder).mkdir(parents=True)
    (tmp_path / "no_clone" / "tests" / "k8s").mkdir(parents=True)

    class Reader:
        def read(self, tools: list[str]) -> HostReading:
            return HostReading(
                cores=8, load1=0.1, mem_available_bytes=GIB, tools=tuple(tools)
            )

    def advertised(registry: Path | None) -> list[str]:
        return (
            HandlerHostCapacityAdvertiseEffect(
                reader=Reader(),
                watermark=lambda _host: (),
                run_root=lambda: tmp_path,
                registry_root=lambda: registry,
            )
            .handle(ModelHostCapacityProbeRequest(host_name="pool-a", tools=["git"]))
            .tools
        )

    ad = advertised(tmp_path)
    assert [t for t in ad if t.startswith("test-folder:")] == [FOLDER_HELD]
    assert "kustomize" in ad
    for registry in (tmp_path / "absent", None):
        assert not [t for t in advertised(registry) if t.startswith("test-folder:")]


def test_the_command_sends_its_words_and_lane_to_placement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``onex lab-work run`` judges with the lane and the command it was given."""
    from tests.unit.lab_work.waiting_pool import FREE, Pool

    pool = Pool(monkeypatch, tmp_path)
    for host in ("worker-a", "worker-b"):
        pool.opening(host, {**FREE, "tools": ["git", "uv"]})
    pool.opening("worker-c", {**FREE, "tools": ["git", "uv", "kustomize"]})
    monkeypatch.setattr(
        HandlerLabPoolPlace,
        "_ledger_lease_rows",
        lambda _self: [
            _hold(
                "worker-a",
                lane="waiting-test",
                until=None,
                stamp="2025-01-01T00:00:00Z",
            ),
            _hold(
                "worker-b",
                lane="someone-else",
                hold_id="2025-01-01T00:00:00Z-someone-else",
                until=None,
                stamp="2025-01-01T00:00:00Z",
            ),
        ],
    )

    pool.run(wait=None, words=("uv", "run", "pytest", "tests/ci"))
    # worker-b is leased to another lane; this lane holds worker-a's lease.
    assert [s.host for s in pool.sent] == ["worker-a"]

    pool.run(wait=None, words=("uv", "run", "pytest", "tests/k8s"))
    assert [s.host for s in pool.sent] == ["worker-c"]
