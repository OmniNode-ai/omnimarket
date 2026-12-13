# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Local snapshot thinning: the pure decision and the tmutil effect, on recorded tmutil output."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from omnimarket.models.model_local_snapshot_thinning import (
    ModelLocalSnapshot,
    ModelLocalSnapshotThinningRequest,
)
from omnimarket.nodes.node_host_hygiene_decision_compute.handlers.handler_local_snapshot_thinning import (
    HandlerLocalSnapshotThinning,
    decide_snapshot_thinning,
)
from omnimarket.nodes.node_host_hygiene_orchestrator.handlers.handler_local_snapshot_thinning import (
    SnapshotParseError,
    extract_mounted_dates,
    main,
    parse_listlocalsnapshots,
    thin_local_snapshots,
)

FIX = Path(__file__).parent / "fixtures"
LISTING = (FIX / "tmutil_listlocalsnapshots_root.txt").read_text()
EMPTY = (FIX / "tmutil_listlocalsnapshots_none.txt").read_text()
MOUNT = (FIX / "mount_with_backup_snapshot.txt").read_text()
DATES = [
    "2026-12-10-040112",
    "2026-12-11-050233",
    "2026-12-12-061504",
    "2026-12-13-071122",
    "2026-12-13-091845",
]


def _snaps(dates: list[str] = DATES) -> tuple[ModelLocalSnapshot, ...]:
    return tuple(
        ModelLocalSnapshot(
            name=f"com.apple.TimeMachine.{d}.local",
            date=datetime.strptime(d, "%Y-%m-%d-%H%M%S"),
        )
        for d in dates
    )


def _req(
    free: float, keep: int = 2, thin_below: float = 20.0, mounted: tuple[str, ...] = ()
) -> ModelLocalSnapshotThinningRequest:
    return ModelLocalSnapshotThinningRequest(
        snapshots=_snaps(),
        free_percent=free,
        keep_newest=keep,
        thin_below_free_percent=thin_below,
        mounted_names=mounted,
    )


@pytest.mark.unit
def test_parse_recorded_listing() -> None:
    snaps = parse_listlocalsnapshots(LISTING)
    assert [s.name for s in snaps] == [
        f"com.apple.TimeMachine.{d}.local" for d in DATES
    ]
    assert snaps[0].date == datetime(2026, 12, 10, 4, 1, 12)


@pytest.mark.unit
def test_parse_header_only_is_zero_snapshots() -> None:
    assert parse_listlocalsnapshots(EMPTY) == ()


@pytest.mark.unit
@pytest.mark.parametrize(
    "text",
    [
        "",
        "tmutil: error: something\n",
        LISTING + "garbage line\n",
        LISTING.replace("2026-12-11-050233", "2026-12-11-05"),
        LISTING.replace("Snapshots for volume group containing disk /:\n", ""),
    ],
)
def test_parse_refuses_on_any_error(text: str) -> None:
    with pytest.raises(SnapshotParseError):
        parse_listlocalsnapshots(text)


@pytest.mark.unit
def test_mounted_names_from_mount_output() -> None:
    assert extract_mounted_dates(MOUNT) == (
        "com.apple.TimeMachine.2026-12-12-061504.local",
    )


@pytest.mark.unit
def test_free_space_above_threshold_deletes_nothing() -> None:
    d = decide_snapshot_thinning(_req(free=45.0))
    assert d.delete == ()
    assert d.reason == "free_space_ok"


@pytest.mark.unit
def test_low_free_space_deletes_all_but_newest_n() -> None:
    d = decide_snapshot_thinning(_req(free=8.0, keep=2))
    assert [s.date.strftime("%Y-%m-%d-%H%M%S") for s in d.delete] == DATES[:3]
    assert d.reason == "thinned"


@pytest.mark.unit
def test_mounted_snapshot_is_never_deleted() -> None:
    mounted = ("com.apple.TimeMachine.2026-12-12-061504.local",)
    d = decide_snapshot_thinning(_req(free=8.0, keep=2, mounted=mounted))
    assert mounted[0] not in [s.name for s in d.delete]
    assert len(d.delete) == 2


@pytest.mark.unit
def test_keep_covers_everything() -> None:
    assert decide_snapshot_thinning(_req(free=1.0, keep=9)).delete == ()


@pytest.mark.unit
def test_input_order_does_not_matter() -> None:
    req = _req(free=8.0)
    rev = req.model_copy(update={"snapshots": tuple(reversed(req.snapshots))})
    assert decide_snapshot_thinning(rev) == decide_snapshot_thinning(req)


@pytest.mark.unit
def test_settings_have_no_default() -> None:
    with pytest.raises(ValidationError):
        ModelLocalSnapshotThinningRequest(snapshots=(), free_percent=10.0)  # type: ignore[call-arg]


@pytest.mark.unit
def test_handler_class_handles_request() -> None:
    assert HandlerLocalSnapshotThinning().handle(_req(free=8.0)).delete


class _Tmutil:
    def __init__(self, listing: str, mount: str = "") -> None:
        self.listing = listing
        self.mount = mount
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, argv: tuple[str, ...]) -> tuple[int, str]:
        self.calls.append(argv)
        if argv[:2] == ("tmutil", "listlocalsnapshots"):
            return 0, self.listing
        if argv[0] == "mount":
            return 0, self.mount
        return 0, ""


@pytest.mark.unit
def test_effect_deletes_chosen_by_date_arg() -> None:
    run = _Tmutil(LISTING, MOUNT)
    result = thin_local_snapshots(
        run=run, free_percent=8.0, keep_newest=2, thin_below_free_percent=20.0
    )
    deletes = [c for c in run.calls if c[:2] == ("tmutil", "deletelocalsnapshots")]
    assert deletes == [
        ("tmutil", "deletelocalsnapshots", "2026-12-10-040112"),
        ("tmutil", "deletelocalsnapshots", "2026-12-11-050233"),
    ]
    assert result.deleted == tuple(c[2] for c in deletes)


@pytest.mark.unit
def test_effect_refuses_on_parse_error_and_deletes_nothing() -> None:
    run = _Tmutil(LISTING + "garbage\n")
    with pytest.raises(SnapshotParseError):
        thin_local_snapshots(
            run=run, free_percent=8.0, keep_newest=2, thin_below_free_percent=20.0
        )
    assert not [c for c in run.calls if c[:2] == ("tmutil", "deletelocalsnapshots")]


@pytest.mark.unit
def test_effect_deletes_nothing_when_free_space_ok() -> None:
    run = _Tmutil(LISTING)
    thin_local_snapshots(
        run=run, free_percent=60.0, keep_newest=2, thin_below_free_percent=20.0
    )
    assert not [c for c in run.calls if c[:2] == ("tmutil", "deletelocalsnapshots")]


@pytest.mark.unit
def test_main_requires_declared_settings() -> None:
    with pytest.raises(SystemExit):
        main([])


@pytest.mark.unit
def test_example_overlay_declares_thinning_settings_in_argv() -> None:
    import yaml

    from omnimarket.models.model_host_hygiene_orchestrator import (
        ModelHostHygieneOrchestratorOverlay,
    )

    node_dir = (
        Path(__file__).parents[4]
        / "src/omnimarket/nodes/node_host_hygiene_orchestrator"
    )
    path = next(node_dir.rglob("lab_work.example.yaml"))
    overlay = ModelHostHygieneOrchestratorOverlay.model_validate(
        yaml.safe_load(path.read_text())
    )
    cleanup = next(
        c for c in overlay.cleanups if c.cleanup_id == "local_snapshot_thinning"
    )
    assert "--keep-newest" in cleanup.argv
    assert "--thin-below-free-percent" in cleanup.argv
