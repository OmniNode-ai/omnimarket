# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The publisher serves the process-health series from its bus projection, and unread past its limit (OMN-23391)."""

from __future__ import annotations

import gzip
import json
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_factory_floor_publish_effect.handlers.handler_factory_floor_publish import (
    HandlerFactoryFloorPublish,
)
from tests.nodes.node_factory_floor_publish_effect.test_factory_floor_publish import (
    LocalSsh,
    _request,
)
from tests.nodes.node_floor_simple_effect.support import NOW, put_projection

pytestmark = pytest.mark.unit

SERIES: dict[str, Any] = {
    "generated_at": NOW.isoformat(),
    "days": [{"date": "2026-11-09"}],
    "summary": {"merged": 3},
}
LOCAL = ".onex_state/process-health/process-health.json"


def _publish(tmp_path: Path, home: Path, request: Any) -> tuple[Any, Any, Any]:
    result = HandlerFactoryFloorPublish(LocalSsh(), wall_clock=lambda: NOW).handle(
        request, environ={}
    )
    site = tmp_path / "site"
    return (
        result,
        json.loads((site / "process-health.json").read_bytes()),
        json.loads((site / "publish-status.json").read_text()),
    )


def _at(tmp_path: Path) -> tuple[Path, Any]:
    request = _request(tmp_path).model_copy(update={"now": NOW})
    return Path(request.home or ""), request


def test_a_fresh_projection_is_served_with_no_local_series_file(tmp_path: Path) -> None:
    home, request = _at(tmp_path)
    put_projection(home, "process_health", SERIES, max_age_s=1800)
    assert not (home / LOCAL).exists()

    result, served, status = _publish(tmp_path, home, request)

    assert result.process_health_published is True
    assert served == {**SERIES, "max_age_s": 1800}
    assert status["process_health_source"] == "projection"
    assert status["process_health_as_of"] == NOW.isoformat().replace("+00:00", "Z") or (
        status["process_health_as_of"] == NOW.isoformat()
    )


@pytest.mark.parametrize(
    ("age_s", "reason"), [(1801, "over its 1800s bound"), (None, "were not written")]
)
def test_an_old_or_absent_projection_is_served_as_unread_over_a_good_local_file(
    tmp_path: Path, age_s: int | None, reason: str
) -> None:
    home, request = _at(tmp_path)
    (home / LOCAL).parent.mkdir(parents=True)
    (home / LOCAL).write_text(json.dumps(SERIES))
    if age_s is not None:
        put_projection(
            home,
            "process_health",
            SERIES,
            as_of=NOW - timedelta(seconds=age_s),
            max_age_s=1800,
        )

    result, served, status = _publish(tmp_path, home, request)

    assert result.process_health_published is False
    assert set(served) == {"schema_version", "unread"}
    assert reason in served["unread"]
    assert status["process_health"] == "absent"


@pytest.mark.parametrize("same_build", [True, False])
def test_the_range_detail_is_attached_only_for_the_published_build(
    tmp_path: Path, same_build: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.nodes.node_factory_floor_publish_effect.handlers import (
        handler_process_health_payload as payload_module,
    )

    policy = payload_module.load_payload_policy().model_copy(
        update={"max_summary_bytes": 400}
    )
    monkeypatch.setattr(payload_module, "load_payload_policy", lambda: policy)
    home, request = _at(tmp_path)
    built = NOW if same_build else NOW - timedelta(seconds=60)
    local = {
        **SERIES,
        "generated_at": built.isoformat(),
        "range_overlay": {"observations": ["x" * 600]},
    }
    (home / LOCAL).parent.mkdir(parents=True)
    (home / LOCAL).write_text(json.dumps(local))
    put_projection(home, "process_health", SERIES, max_age_s=1800)

    result, served, _ = _publish(tmp_path, home, request)

    assert result.process_health_published is True
    assert served["summary"] == SERIES["summary"]
    assert ("detail_file" in served) is same_build
    if same_build:
        detail = (tmp_path / "site" / served["detail_file"]).read_bytes()
        assert json.loads(gzip.decompress(detail)) == local


def test_the_inventory_names_both_process_health_reads_with_their_replacement() -> None:
    inventory = yaml.safe_load(
        (
            Path(__file__).resolve().parents[3]
            / "src/omnimarket/nodes/node_factory_floor_publish_effect"
            / "inventory/floor_inputs.yaml"
        ).read_text()
    )
    rows = {row["id"]: row for row in inventory["inputs"]}

    for row_id in ("process_health_series", "process_health_range_detail"):
        assert rows[row_id]["replacement"] == {
            "node": "node_process_health_effect",
            "topic": "onex.snapshot.projection.process-health.v1",
            "status": "new",
        }
        assert rows[row_id]["ticket"] == "OMN-28981"
