# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The process writer's path and refresh gate; the published series and reports manifest come from its projection."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest

from omnimarket.nodes.node_factory_floor_publish_effect.handlers.handler_factory_floor_publish import (
    HandlerFactoryFloorPublish,
    load_runtime,
)
from omnimarket.nodes.node_factory_floor_publish_effect.handlers.handler_reports_publish import (
    HandlerReportsPublish,
)
from omnimarket.nodes.node_factory_floor_publish_effect.models.model_factory_floor_publish import (
    ModelReportsPublishRequest,
)
from omnimarket.nodes.node_process_health_effect.handlers.handler_process_health_run import (
    load_runtime_io,
    resolve_output,
)
from omnimarket.nodes.node_process_health_effect.models.model_process_health_run import (
    ModelProcessHealthRunRequest,
)
from tests.nodes.node_factory_floor_publish_effect.test_factory_floor_publish import (
    HEALTH,
    HEALTH_MODULE,
    PLUGIN,
    LocalSsh,
    Scripted,
    _program_calls,
    _refresh_request,
)
from tests.nodes.node_floor_simple_effect.support import put_projection

pytestmark = pytest.mark.unit
NOW = datetime(2026, 12, 17, 13, tzinfo=UTC)


def _writer_path(env: dict[str, str]) -> Path:
    return resolve_output(
        load_runtime_io(),
        ModelProcessHealthRunRequest(environ=env, generated_at=NOW),
    )


@pytest.mark.parametrize("override", [False, True])
def test_publication_and_manifest_follow_writer_even_with_old_registry_copy(
    tmp_path: Path, override: bool
) -> None:
    request = _refresh_request(tmp_path)
    registry = Path(request.home or "") / load_runtime().process_health_relpath
    registry.parent.mkdir(parents=True)
    registry.write_text(json.dumps(HEALTH))
    old = NOW.timestamp() - 3600
    os.utime(registry, (old, old))
    env = {**PLUGIN, "ONEX_STATE_DIR": str(tmp_path / "runtime")}
    if override:
        env["ONEX_PROCESS_HEALTH_OUTPUT"] = str(tmp_path / "override/series.json")
    current = _writer_path(env)
    current.parent.mkdir(parents=True)
    series = {**HEALTH, "generated_at": "2026-12-17T12:52:49Z"}
    current.write_text(json.dumps(series))
    os.utime(current, (NOW.timestamp(), NOW.timestamp()))
    as_of = datetime.fromisoformat(series["generated_at"])
    put_projection(Path(request.home or ""), "process_health", series, as_of=as_of)
    request = request.model_copy(update={"now": NOW})
    runner = Scripted({"--json": (0, b"[]", b"")})
    HandlerFactoryFloorPublish(runner, wall_clock=lambda: NOW).handle(
        request, environ=env
    )
    assert HEALTH_MODULE not in _program_calls(runner)
    site = tmp_path / "site"
    served = json.loads((site / "process-health.json").read_bytes())
    assert served == {**series, "max_age_s": 900}
    HandlerReportsPublish(LocalSsh()).handle(
        ModelReportsPublishRequest(home=request.home, overlay=request.overlay, now=NOW),
        environ=env,
    )
    manifest = json.loads((site / "reports/manifest.json").read_bytes())
    entry = next(r for r in manifest["reports"] if r["id"] == "process_health")
    assert entry["data"][0]["as_of"] == series["generated_at"]


@pytest.mark.parametrize("content", [None, "not json", "{}"])
def test_missing_or_bad_configured_source_does_not_reuse_valid_registry_copy(
    tmp_path: Path, content: str | None
) -> None:
    request = _refresh_request(tmp_path)
    registry = Path(request.home or "") / load_runtime().process_health_relpath
    registry.parent.mkdir(parents=True)
    registry.write_text(json.dumps(HEALTH))
    env = {**PLUGIN, "ONEX_STATE_DIR": str(tmp_path / "runtime")}
    if content is not None:
        current = _writer_path(env)
        current.parent.mkdir(parents=True)
        current.write_text(content)
        os.utime(current, (NOW.timestamp(), NOW.timestamp()))
    runner = Scripted({HEALTH_MODULE: (1, b"", b"unread")})
    result = HandlerFactoryFloorPublish(runner, wall_clock=lambda: NOW).handle(
        request, environ=env
    )
    assert HEALTH_MODULE in _program_calls(runner)
    assert not result.process_health_published
    report = HandlerReportsPublish(LocalSsh()).handle(
        ModelReportsPublishRequest(home=request.home, overlay=request.overlay),
        environ=env,
    )
    assert "process_health:process-health.json" in report.unread


@pytest.mark.parametrize(
    ("stamp", "fresh"),
    [
        ("2026-12-17T13:00:00Z", True),
        ("2026-12-17T07:45:01-05:00", True),
        ("2026-12-17T12:45:00Z", False),
        ("2026-11-20T14:55:08Z", False),
        ("2026-12-17T13:00:00.000001Z", False),
        ("2026-12-17T12:59:59", False),
        ("2026-12-32T12:59:59Z", False),
        ("unread", False),
    ],
)
def test_fresh_mtime_cannot_disguise_a_bad_series_clock(
    tmp_path: Path, stamp: str, fresh: bool
) -> None:
    env = {"ONEX_STATE_DIR": str(tmp_path / "runtime")}
    current = _writer_path(env)
    current.parent.mkdir(parents=True)
    current.write_text(json.dumps({**HEALTH, "generated_at": stamp}))
    os.utime(current, (NOW.timestamp(), NOW.timestamp()))
    step = next(s for s in load_runtime().steps if s.name == "process_health")
    assert step.fresh_seconds == 900
    publisher = HandlerFactoryFloorPublish(wall_clock=lambda: NOW)
    assert publisher._fresh_output(step, tmp_path, env) is fresh
