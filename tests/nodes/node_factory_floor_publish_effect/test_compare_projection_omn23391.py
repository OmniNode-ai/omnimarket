# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-23391: the compare page takes the comparison from its bus projection, not from a file.

The compare node publishes the comparison with the time of the data it read, the publisher serves the projection the
reader wrote into its bundle, and a projection that is absent or older than its bound is served as unread, even when the
old file is still on the disk.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import timedelta
from pathlib import Path

import pytest
import yaml

from omnimarket.handlers.emission_sink import InMemoryEmissionSink
from omnimarket.handlers.floor_projection import fold_publications
from omnimarket.models.floor_projection import (
    ModelFloorProjectionBundle,
    ModelFloorProjectionEntry,
    ModelFloorProjectionEnvelope,
    ModelFloorProjectionPublishOverlay,
)
from omnimarket.nodes.node_floor_compare_effect.handlers.handler_floor_compare import (
    HandlerFloorCompare,
    load_runtime,
)
from omnimarket.nodes.node_floor_compare_effect.models.model_floor_compare import (
    ModelFloorCompareRequest,
)
from tests.nodes.node_factory_floor_publish_effect.test_compare_page import (
    _publish_and_read,
    _render,
)
from tests.nodes.node_factory_floor_publish_effect.test_factory_floor_publish import (
    _home,
)
from tests.nodes.node_floor_compare_effect.support import (
    NOW,
    OVERLAY,
    RT,
    seed,
    served_floor,
    snap,
)

pytestmark = pytest.mark.unit

TOPIC = "onex.snapshot.projection.floor-compare.v1"
BUNDLE = ".onex_state/floor-projection/projection-reads.json"


def _publication_env(tmp_path: Path) -> dict[str, str]:
    overlay = tmp_path / "compare-projection.yaml"
    overlay.write_text(
        yaml.safe_dump(
            {
                "bus": "kafka",
                "kafka_bootstrap": "broker.invalid:9092",
                "projection_id": "floor_compare",
            }
        ),
        encoding="utf-8",
    )
    return {"ONEX_FLOOR_COMPARE_PROJECTION_OVERLAY": str(overlay)}


def _run_compare(
    home: Path, env: Mapping[str, str], sent: list[tuple[str, bytes]]
) -> str:
    async def send(
        overlay: ModelFloorProjectionPublishOverlay,
        environ: Mapping[str, str],
        topic: str,
        envelope: ModelFloorProjectionEnvelope,
    ) -> bool:
        sent.append((topic, envelope.model_dump_json().encode()))
        return True

    simple = home / RT.simple_relpath
    simple.parent.mkdir(parents=True, exist_ok=True)
    simple.write_text(json.dumps(served_floor()), encoding="utf-8")
    seed(home, snap(1, {"open_prs": 12, "merges": 4}))
    result = HandlerFloorCompare(
        sink=InMemoryEmissionSink(), clock=lambda: NOW, publish=send
    ).run(
        ModelFloorCompareRequest(home=str(home), now=NOW, overlay=OVERLAY),
        environ=env,
    )
    assert result.ok
    return result.projection


def test_the_comparison_is_published_with_the_time_of_its_data(
    tmp_path: Path,
) -> None:
    sent: list[tuple[str, bytes]] = []
    status = _run_compare(tmp_path, _publication_env(tmp_path), sent)

    assert status == "published"
    assert {topic for topic, _ in sent} == {TOPIC} == {load_runtime().publish.topic}
    held = fold_publications([raw for _, raw in sent], "floor_compare").envelope
    assert held is not None
    file_doc = json.loads((tmp_path / RT.output_relpath).read_bytes())
    assert held.payload == file_doc
    assert held.as_of.isoformat() == file_doc["generated_at"].replace("Z", "+00:00")


def test_no_publish_overlay_means_not_configured_and_the_cycle_still_writes(
    tmp_path: Path,
) -> None:
    sent: list[tuple[str, bytes]] = []
    status = _run_compare(tmp_path, {}, sent)

    assert status.startswith("not configured")
    assert sent == []
    assert (tmp_path / RT.output_relpath).is_file()


def _write_bundle(home: Path, payload: dict, age_s: int) -> None:
    path = home / BUNDLE
    path.parent.mkdir(parents=True, exist_ok=True)
    entry = ModelFloorProjectionEntry(
        projection_id="floor_compare",
        status="read",
        max_age_s=900,
        read_at=NOW,
        as_of=NOW - timedelta(seconds=age_s),
        producer="node_floor_compare_effect",
        payload=payload,
    )
    path.write_text(
        ModelFloorProjectionBundle(
            read_at=NOW, entries={"floor_compare": entry}
        ).model_dump_json(),
        encoding="utf-8",
    )


def _served(tmp_path: Path) -> tuple[dict, str]:
    served = _publish_and_read(tmp_path, ("floor-compare.json", "publish-status.json"))
    return (
        json.loads(served["floor-compare.json"]),
        json.loads(served["publish-status.json"])["floor_compare"],
    )


def _payload() -> dict:
    return {"schema_id": "omni.floor-compare/1", "marker": "from-the-projection"}


def test_the_served_comparison_is_the_projection_and_needs_no_file(
    tmp_path: Path,
) -> None:
    home = _home(tmp_path)
    assert not (home / RT.output_relpath).exists()
    _write_bundle(home, _payload(), age_s=60)

    doc, status = _served(tmp_path)

    assert doc == _payload()
    assert status == "published"


@pytest.mark.parametrize(
    ("age_s", "reason"),
    [(901, "older"), (None, "not written")],
)
def test_a_stale_or_absent_projection_is_served_unread_beside_an_old_file(
    tmp_path: Path, age_s: int | None, reason: str
) -> None:
    home = _home(tmp_path)
    old = home / RT.output_relpath
    old.parent.mkdir(parents=True, exist_ok=True)
    old.write_text(json.dumps({"marker": "old-file"}), encoding="utf-8")
    if age_s is not None:
        _write_bundle(home, _payload(), age_s=age_s)

    doc, status = _served(tmp_path)

    assert doc["unread"] is True
    assert "marker" not in doc
    assert status.startswith("unread: ")
    assert ("over its 900s bound" if reason == "older" else reason) in doc["reason"]


def test_the_page_draws_an_unread_comparison_as_unread() -> None:
    drawn = _render(
        json.dumps({"unread": True, "reason": "the projection is old"}).encode(), ""
    )

    assert "unread" in drawn["alert"]
    assert "the projection is old" in drawn["alert"]
    assert drawn["cards"] == ""
    assert drawn["dbody"] == ""


def test_the_page_draws_a_comparison_past_its_limit_as_unread(
    tmp_path: Path,
) -> None:
    sent: list[tuple[str, bytes]] = []
    _run_compare(tmp_path, {}, sent)
    doc = json.loads((tmp_path / RT.output_relpath).read_bytes())
    doc["generated_at"] = (NOW - timedelta(seconds=901)).isoformat()

    drawn = _render(json.dumps(doc).encode(), "")

    assert "unread" in drawn["alert"]
    assert drawn["cards"] == ""
    assert drawn["dbody"] == ""
    assert drawn["title"].startswith("UNREAD ")
