# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lab-fill unit reads its work from the bus on a lab host that holds no file of the operator's Mac (OMN-24419).

The unit on a lab host refused every pass for weeks because its work sources were two files that exist only on the
operator's Mac (the integration ledger and the PR watcher's state). The integration pass publishes its readings and the
watcher feeds the PR state projection, so a source declared as ``integration_projection`` or ``pr_state_projection``
reads those. The failing control is each refusal: a projection with no publication, a publication past its bound, a
projection that refuses the read, and a row past its bound each end the pass with the source named and launch nothing.
"""

from __future__ import annotations

import io
import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.handlers.floor_projection.snapshot_source import InMemorySnapshotSource
from omnimarket.models.floor_projection import ModelFloorProjectionEnvelope
from omnimarket.models.integration_reading import (
    EnumIntegrationGapClass,
    EnumIntegrationState,
    ModelIntegrationReading,
    ModelIntegrationReadingBatch,
)
from omnimarket.models.pr_state.model_pr_state_page_fetch import (
    ModelPrStatePageRequest,
    ModelPrStatePageResult,
)
from omnimarket.models.pr_state.model_pr_state_projection_page import (
    ModelPrStateProjectionPage,
    ModelPrStateProjectionRefusal,
)
from omnimarket.nodes.node_integration_projection_compute.handlers.handler_integration_projection import (
    HandlerIntegrationProjection,
)
from omnimarket.nodes.node_lab_fill_effect.handlers.handler_lab_fill_select import (
    HandlerLabFillSelect,
)
from omnimarket.nodes.node_lab_fill_effect.protocols.local_lab_fill_live_work import (
    LiveWorkBusReads,
)
from omnimarket.nodes.node_lab_fill_effect.runtime_lab_fill_tick import main

from .test_lab_fill_select import FakeLedgerRows
from .test_runtime_lab_fill_tick import T0, clock_at, write_snapshot, write_unit

pytestmark = pytest.mark.unit

TOPIC = "onex.snapshot.projection.floor-integration.v1"
BOUND_S = 7800
PAGE_BOUND_S = 900

BUS_SOURCES: dict[str, Any] = {
    "integration_ledger": None,
    "pr_watcher": None,
    "goal_tickets": None,
    "integration_projection": {
        "overlay_id": "node_floor_projection_read_effect",
        "file_env": "ONEX_FLOOR_PROJECTION_OVERLAY",
        "projection_id": "integration",
        "group_prefix": "lab-fill-test",
    },
    "pr_state_projection": {"max_age_seconds": PAGE_BOUND_S},
}


def _reading(number: int, title: str, owner: str) -> ModelIntegrationReading:
    merged = T0 - timedelta(hours=2, minutes=-number)
    return ModelIntegrationReading(
        repository="omnimarket",
        number=number,
        title=title,
        merged_at=merged,
        target="worker on h051",
        state=EnumIntegrationState.NOT_RUNNING,
        gap_class=EnumIntegrationGapClass.NEEDS_UNIT,
        gap="unit missing",
        step="install it",
        owner=owner,
        read_at=merged,
        origin="test-pass",
    )


def publication(as_of: datetime) -> bytes:
    """The integration pass's publication: one unowned line naming a ticket, one owned, one naming no ticket."""
    projection = HandlerIntegrationProjection().handle(
        ModelIntegrationReadingBatch(
            as_of=as_of,
            origin="test-pass",
            readings=(
                _reading(41, "OMN-41: wire the unit", "NONE"),
                _reading(42, "OMN-42: owned elsewhere", "lane-x"),
                _reading(43, "no ticket in this title", "NONE"),
            ),
        )
    )
    return (
        ModelFloorProjectionEnvelope(
            projection_id="integration",
            as_of=as_of,
            producer="node_integration_reading_publish_effect:test",
            payload=projection.model_dump(mode="json"),
        )
        .model_dump_json()
        .encode()
    )


def _pr_row(
    number: int, *, verdict: str = "RED", seen: datetime = T0
) -> dict[str, Any]:
    return {
        "repo": "OmniNode-ai/omnimarket",
        "pr_number": number,
        "state": "open",
        "head_sha": f"{number:040d}",
        "base": "dev",
        "head_ref": f"omn-{number}-change",
        "title": f"OMN-{number}: change {number}",
        "draft": False,
        "author": "someone",
        "author_is_bot": False,
        "labels": [],
        "armed": False,
        "queued": False,
        "watcher_class": "none",
        "required_verdict": verdict,
        "red_contexts": [],
        "pending_contexts": [],
        "ci_read_at": "",
        "merged_at": "",
        "observed_at": seen.isoformat(),
    }


def pr_page(rows: list[dict[str, Any]], *, truncated: bool = False) -> Any:
    def read(request: ModelPrStatePageRequest) -> ModelPrStatePageResult:
        return ModelPrStatePageResult(
            result=ModelPrStateProjectionPage.model_validate(
                {"topic": request.topic, "rows": rows, "truncated": truncated}
            )
        )

    return read


def unit(tmp_path: Path) -> dict[str, str]:
    """A lab host's unit: no ledger file, no watcher state file, the work sources declared as bus reads."""
    env = write_unit(tmp_path, work_sources=BUS_SOURCES)
    (tmp_path / "watcher-state.json").unlink()
    floor = Path(env["ONEX_SKILL_OVERLAY_ROOTS"]) / "node_floor_projection_read_effect"
    floor.mkdir()
    (floor / "overlay.yaml").write_text(
        yaml.safe_dump(
            {
                "bus": "inmemory",
                "read_window_s": 1.0,
                "projections": {"integration": {"topic": TOPIC, "max_age_s": BOUND_S}},
            }
        ),
        encoding="utf-8",
    )
    write_snapshot(tmp_path)
    return env


def run_plan(
    env: dict[str, str], tmp_path: Path, reads: LiveWorkBusReads
) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = main(
        ["--plan", "--state-dir", str(tmp_path / "state")],
        environ=env,
        clock=clock_at(0),
        selector=HandlerLabFillSelect(FakeLedgerRows()),
        stdout=out,
        stderr=err,
        bus_reads=reads,
    )
    return code, out.getvalue(), err.getvalue()


def held(*publications: bytes) -> InMemorySnapshotSource:
    return InMemorySnapshotSource({TOPIC: list(publications)})


def test_both_sources_are_read_from_the_bus_with_no_file(tmp_path: Path) -> None:
    env = unit(tmp_path)
    reads = LiveWorkBusReads(
        snapshots=held(publication(T0 - timedelta(minutes=5))),
        pr_state_page=pr_page([_pr_row(7), _pr_row(8, verdict="GREEN")]),
    )
    code, out, err = run_plan(env, tmp_path, reads)
    assert code == 0, err
    assert json.loads(out)["hosts"]
    assert (
        "work: integration-projection=1(skipped:no-ticket:1,owned:1) pr-state-projection=1"
        in err
    )
    heartbeat = json.loads((tmp_path / "state" / "last-run.json").read_text("utf-8"))
    assert heartbeat["status"] == "ran"


def test_a_publication_past_its_bound_refuses_naming_the_source(tmp_path: Path) -> None:
    env = unit(tmp_path)
    stale = T0 - timedelta(seconds=BOUND_S + 60)
    reads = LiveWorkBusReads(
        snapshots=held(publication(stale)), pr_state_page=pr_page([_pr_row(7)])
    )
    code, out, err = run_plan(env, tmp_path, reads)
    assert code == 69
    assert out == ""
    assert "REFUSED reason=work-source:integration-projection" in err
    assert "MISSING integration-projection" in err


def test_a_topic_with_no_publication_refuses(tmp_path: Path) -> None:
    env = unit(tmp_path)
    reads = LiveWorkBusReads(snapshots=held(), pr_state_page=pr_page([_pr_row(7)]))
    code, out, err = run_plan(env, tmp_path, reads)
    assert code == 69
    assert out == ""
    assert "holds no valid publication of integration" in err


def test_a_projection_that_refuses_the_read_refuses_the_pass(tmp_path: Path) -> None:
    env = unit(tmp_path)

    def refused(_: ModelPrStatePageRequest) -> ModelPrStatePageResult:
        return ModelPrStatePageResult(
            result=ModelPrStateProjectionRefusal(
                status_code=0, error="projection_unreachable"
            )
        )

    reads = LiveWorkBusReads(
        snapshots=held(publication(T0 - timedelta(minutes=5))), pr_state_page=refused
    )
    code, out, err = run_plan(env, tmp_path, reads)
    assert code == 69
    assert out == ""
    assert "REFUSED reason=work-source:pr-state-projection" in err
    assert "projection_unreachable" in err


def test_an_old_red_row_is_still_placed_while_the_projection_is_fresh(
    tmp_path: Path,
) -> None:
    """A row is written when its pull request changes: a red row hours old is current while a newer row shows the watcher alive."""
    env = unit(tmp_path)
    old = T0 - timedelta(hours=5)
    reads = LiveWorkBusReads(
        snapshots=held(publication(T0 - timedelta(minutes=5))),
        pr_state_page=pr_page(
            [_pr_row(7, seen=old), _pr_row(8, verdict="GREEN", seen=old)]
        ),
    )
    code, _, err = run_plan(env, tmp_path, reads)
    assert code == 69, err
    assert "MISSING pr-state-projection age=18000" in err
    live = LiveWorkBusReads(
        snapshots=reads.snapshots,
        pr_state_page=pr_page([_pr_row(7, seen=old), _pr_row(8)]),
    )
    code, _, err = run_plan(env, tmp_path, live)
    assert code == 0, err
    assert "pr-state-projection=2" in err


def test_a_projection_with_no_row_refuses(tmp_path: Path) -> None:
    env = unit(tmp_path)
    reads = LiveWorkBusReads(
        snapshots=held(publication(T0 - timedelta(minutes=5))),
        pr_state_page=pr_page([]),
    )
    code, out, err = run_plan(env, tmp_path, reads)
    assert code == 69
    assert out == ""
    assert "REFUSED reason=work-source:pr-state-projection" in err


def test_a_truncated_page_is_counted_not_read_as_whole(tmp_path: Path) -> None:
    env = unit(tmp_path)
    reads = LiveWorkBusReads(
        snapshots=held(publication(T0 - timedelta(minutes=5))),
        pr_state_page=pr_page([_pr_row(7)], truncated=True),
    )
    code, _, err = run_plan(env, tmp_path, reads)
    assert code == 0, err
    assert "pr-state-projection=1(skipped:page-truncated:1)" in err


def test_a_kind_declared_both_ways_is_refused() -> None:
    from omnimarket.nodes.node_lab_fill_effect.models.model_lab_fill_work_sources import (
        ModelLabFillWorkSources,
    )

    with pytest.raises(ValueError, match="declared twice"):
        ModelLabFillWorkSources.model_validate(
            {
                **BUS_SOURCES,
                "pr_watcher": {
                    "path": "x.json",
                    "max_tick_age_seconds": 1,
                    "max_resync_age_seconds": 1,
                },
            }
        )
