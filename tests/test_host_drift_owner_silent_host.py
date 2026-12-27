# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A required host's silence in the fleet record is one owned item with one live lane at a time (OMN-27878 AC6).

The fleet record and the manifest are written here in the shape the host drift checker gives them; the node reads
them through its own file reader. Failing controls: a read-only host, a host whose drift job is switched off and a
host no longer in the manifest yield nothing; a record that hears no other host yields nothing and says why.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_host_drift_owner_dispatch_effect.adapters.fleet_record import (
    FileSilentHosts,
)
from omnimarket.nodes.node_host_drift_owner_dispatch_effect.adapters.inmemory_adapters import (
    InMemoryBriefPreparer,
    InMemoryDispatchRecord,
    InMemoryDriftOpenItems,
    InMemoryLanePlacer,
    InMemoryLiveLanes,
)
from omnimarket.nodes.node_host_drift_owner_dispatch_effect.handlers.handler_host_drift_owner_dispatch import (
    HandlerHostDriftOwnerDispatch,
)
from omnimarket.nodes.node_host_drift_owner_dispatch_effect.models import (
    ModelDriftOwnerRequest,
    ModelDriftOwnerResult,
)
from omnimarket.nodes.node_host_drift_owner_dispatch_effect.overlay import (
    ModelDriftOwnerOverlay,
    ModelSilentHostSettings,
)
from tests.nodes.node_host_drift_owner_dispatch_effect.support import (
    CLAUDE_DIR,
    RUNNER_PATH,
    overlay,
)

pytestmark = pytest.mark.unit

_STAMP = "%Y-%m-%dT%H:%M:%SZ"
NOW = datetime(2026, 11, 13, 16, 0, 0, tzinfo=UTC)
OWN = "h-own"
SILENT = "h-silent"
CAUSE = f"host-drift:{SILENT}:host-silent"
STALE_AFTER = 2100

MANIFEST = {
    "heartbeat_stale_seconds": STALE_AFTER,
    "hosts": {
        OWN: {"role": "worker"},
        SILENT: {"role": "worker"},
        "h-serving": {"role": "serving"},
        "h-switched-off": {"role": "parked-mac"},
    },
    "roles": {
        "worker": {"units": []},
        "serving": {"read_only": True},
        "parked-mac": {"launchd_disabled": ["example.drift-job"]},
    },
}


def _beat(age: timedelta | None) -> str | None:
    return None if age is None else (NOW - age).strftime(_STAMP)


class Pass:
    def __init__(
        self,
        tmp_path: Path,
        heartbeats: dict[str, timedelta | None],
        *,
        enabled: tuple[str, ...] = (OWN,),
        excluded_keys: tuple[str, ...] = (),
        covered: tuple[str, ...] = (),
    ) -> None:
        self.fleet = tmp_path / "fleet.json"
        manifest = tmp_path / "manifest.yaml"
        manifest.write_text(yaml.safe_dump(MANIFEST), encoding="utf-8")
        self.beats(heartbeats)
        settings = ModelSilentHostSettings(
            enabled_hosts=enabled,
            fleet_path="fleet.json",
            manifest_path="manifest.yaml",
            drift_units=("example.drift-job",),
        )
        base = overlay()
        used: ModelDriftOwnerOverlay = base.model_copy(
            update={"silent_hosts": settings, "excluded_keys": excluded_keys}
        )
        self.clock = NOW
        self.record = InMemoryDispatchRecord()
        briefs = self.briefs = InMemoryBriefPreparer()
        self.runner = InMemoryLanePlacer(briefs)
        self.live = InMemoryLiveLanes(covered)
        self.handler = HandlerHostDriftOwnerDispatch(
            overlay=used,
            items=InMemoryDriftOpenItems(OWN),
            live=self.live,
            record=self.record,
            briefs=briefs,
            runner=self.runner,
            runner_path=RUNNER_PATH,
            claude_dir=CLAUDE_DIR if used.dispatch.claude_dir_env else "",
            clock=lambda: self.clock,
            silent=FileSilentHosts(self.fleet, manifest, settings.drift_units),
        )

    def beats(self, heartbeats: dict[str, timedelta | None]) -> None:
        # A record is evidence of silence only while it hears another host.
        heartbeats = {"h-serving": FRESH, **heartbeats}
        document = {
            "folded_at": NOW.strftime(_STAMP),
            "status_line": "unused",
            "hosts": [
                {"host": host, "last_heartbeat_at": _beat(age), "open": []}
                for host, age in heartbeats.items()
            ],
        }
        self.fleet.write_text(json.dumps(document), encoding="utf-8")

    def run(self, *, dry_run: bool = False) -> ModelDriftOwnerResult:
        return self.handler.handle(ModelDriftOwnerRequest(dry_run=dry_run))


FRESH = timedelta(seconds=60)
LONG = timedelta(hours=53)


def test_a_stale_required_host_is_one_item_with_one_lane(tmp_path: Path) -> None:
    p = Pass(tmp_path, {OWN: FRESH, SILENT: LONG})
    first = p.run()
    (lane,) = first.lanes
    assert lane.cause_key == CAUSE
    assert lane.started
    brief = p.briefs.briefs[f"{lane.lane}-brief.md"]
    assert f"Host: {SILENT}" in brief
    assert (NOW - LONG).strftime(_STAMP) in brief
    # the next pass, and a lane the ledger shows live, place no second one
    assert p.run().lanes == ()
    p.record.record.clear()
    p.live.covered_causes = (CAUSE,)
    assert p.run().lanes == ()
    assert len(p.runner.placed) == 1


def test_a_heartbeat_inside_the_bound_is_no_item(tmp_path: Path) -> None:
    p = Pass(tmp_path, {OWN: FRESH, SILENT: timedelta(seconds=STALE_AFTER)})
    result = p.run()
    assert (result.items_read, result.lanes) == (0, ())


def test_a_never_received_heartbeat_is_owned_once_it_passes_the_bound(
    tmp_path: Path,
) -> None:
    p = Pass(tmp_path, {OWN: FRESH, SILENT: None})
    first = p.run()
    assert first.lanes == ()
    assert [s.reason for s in first.skipped] == ["below-bound"]
    p.clock = NOW + timedelta(hours=7)
    later = timedelta(hours=-7)
    p.beats({OWN: later, "h-serving": later, SILENT: None})
    (lane,) = p.run().lanes
    assert lane.cause_key == CAUSE
    assert "never" in p.briefs.briefs[f"{lane.lane}-brief.md"]
    assert p.run().lanes == ()


def test_a_dry_run_keeps_no_record_of_silence(tmp_path: Path) -> None:
    p = Pass(tmp_path, {OWN: FRESH, SILENT: None})
    p.run(dry_run=True)
    assert p.record.record == {}


def test_a_host_absent_from_the_record_is_never_received(tmp_path: Path) -> None:
    p = Pass(tmp_path, {OWN: FRESH})
    result = p.run()
    assert result.items_read == 1
    assert [s.reason for s in result.skipped] == ["below-bound"]


def test_read_only_switched_off_and_removed_hosts_yield_none(tmp_path: Path) -> None:
    p = Pass(
        tmp_path,
        {
            OWN: FRESH,
            SILENT: FRESH,
            "h-serving": LONG,
            "h-switched-off": LONG,
            "h-removed": LONG,
        },
    )
    result = p.run()
    assert (result.items_read, result.lanes, result.silent_unread) == (0, (), "")


def test_excluded_keys_apply_to_the_silent_item(tmp_path: Path) -> None:
    p = Pass(tmp_path, {OWN: FRESH, SILENT: LONG}, excluded_keys=("host-silent",))
    assert p.run().lanes == ()


def test_only_an_enabled_host_reads_the_fleet_record(tmp_path: Path) -> None:
    p = Pass(tmp_path, {OWN: FRESH, SILENT: LONG}, enabled=("h-other",))
    result = p.run()
    assert (result.items_read, result.lanes) == (0, ())


def test_a_record_that_hears_no_other_host_raises_nothing_and_says_so(
    tmp_path: Path,
) -> None:
    p = Pass(tmp_path, {OWN: FRESH, SILENT: LONG, "h-serving": LONG})
    result = p.run()
    assert result.lanes == ()
    assert "no other host" in result.silent_unread
    assert p.record.record == {}


def test_an_unreadable_record_leaves_the_pass_running_and_says_why(
    tmp_path: Path,
) -> None:
    p = Pass(tmp_path, {OWN: FRESH, SILENT: LONG})
    p.fleet.write_text("{", encoding="utf-8")
    result = p.run()
    assert result.lanes == ()
    assert "fleet.json" in result.silent_unread
