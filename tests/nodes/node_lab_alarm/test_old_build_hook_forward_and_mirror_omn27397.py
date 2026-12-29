# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The old-build alarm watches the hook forward consumer and the mirror job (OMN-27397).

Both run outside the list of Deployments the lab rollout moves, so their build is judged by its
age: a running build older than the age the node's contract declares alarms. A local HTTP server
stands for the registry and the cluster API, and the handler is built by the runtime builder.
"""

from __future__ import annotations

import http.server
import json
import threading
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_dev_tag_heartbeat import (
    EnumDevTagHeartbeatOutcome,
    ModelDevTagHeartbeatCommand,
    ModelDevTagHeartbeatResult,
)
from omnimarket.nodes.node_lab_alarm.overlay import ModelLabAlarmOverlay
from omnimarket.nodes.node_lab_alarm.runtime_lab_alarm import (
    build_dev_tag_heartbeat_handler,
)

pytestmark = pytest.mark.unit

_NODE = Path(__file__).resolve().parents[3] / "src/omnimarket/nodes/node_lab_alarm"
_NOW = datetime(2026, 12, 29, 13, 0, tzinfo=UTC)
_IMAGE = "lab/omninode-runtime"
_NEW = "20261229T121000Z-cccccccc"
_PLANTED_OLD = "20261223T134244Z-aaaaaaaa"
_HOOK = "hook-forward"
_MIRROR = "lane-mirror-capacity-a"
_WATCHED_NAMESPACE = "lab-mac-jobs"


def _deployment(name: str, tag: str, replicas: int = 1) -> dict[str, Any]:
    image = f"registry.example:5000/{_IMAGE}:{tag}"
    return {
        "metadata": {"name": name},
        "spec": {
            "replicas": replicas,
            "template": {"spec": {"containers": [{"image": image}]}},
        },
    }


class _Lab:
    """What the fake registry and cluster API answer."""

    def __init__(self) -> None:
        self.lane_tag = _NEW
        self.registry_up = True
        #: None stands for a namespace the job may not list.
        self.watched: dict[str, tuple[int, str]] | None = {
            _HOOK: (1, _NEW),
            _MIRROR: (1, _NEW),
        }


@pytest.fixture
def lab() -> Iterator[tuple[_Lab, str]]:
    state = _Lab()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            prefix = "/apis/apps/v1/namespaces/"
            if self.path == f"/v2/{_IMAGE}/tags/list" and state.registry_up:
                body: dict[str, Any] = {"tags": [_PLANTED_OLD, _NEW]}
            elif self.path == f"{prefix}example-dev/deployments":
                body = {"items": [_deployment("omninode-runtime", state.lane_tag)]}
            elif (
                self.path == f"{prefix}{_WATCHED_NAMESPACE}/deployments"
                and state.watched is not None
            ):
                body = {
                    "items": [
                        _deployment(name, tag, replicas)
                        for name, (replicas, tag) in state.watched.items()
                    ]
                }
            else:
                self.send_error(403)
                return
            payload = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, format: str, *args: object) -> None:
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield state, f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


def _run(
    tmp_path: Path, url: str, *, persist_runs: int = 1, write: bool = False
) -> ModelDevTagHeartbeatResult:
    raw = yaml.safe_load((_NODE / "overlay.example.yaml").read_text(encoding="utf-8"))
    raw["bus"]["backend"] = "runtime"
    raw.pop("alarm_delivery", None)
    mounted = tmp_path / "sa-file"
    mounted.write_text("example\n", encoding="utf-8")
    raw["dev_tag_heartbeat"] = {
        "lab_record": {
            "registry_url": url,
            "image_repository": _IMAGE,
            "source_repository": "omnimarket",
            "deployments": ["omninode-runtime"],
            "cluster_api": {
                "url": url,
                "namespace": "example-dev",
                "token_path": str(mounted),
            },
        },
        "repositories": ["omnimarket"],
        "max_age_seconds": 1800,
        "timeout_seconds": 10,
        "persistence": {
            "persist_runs": persist_runs,
            "streak_path": str(tmp_path / "streaks.json"),
        },
    }
    overlay = ModelLabAlarmOverlay.model_validate(raw)
    assert overlay.dev_tag_heartbeat is not None
    handler = build_dev_tag_heartbeat_handler(
        overlay, overlay.dev_tag_heartbeat, lambda: _NOW
    )
    return handler.handle(
        ModelDevTagHeartbeatCommand(correlation_id="old-build-1", write=write)
    )


def test_current_builds_read_ok_and_both_are_named(
    tmp_path: Path, lab: tuple[_Lab, str]
) -> None:
    _, url = lab
    result = _run(tmp_path, url)
    assert result.outcome is EnumDevTagHeartbeatOutcome.OK
    assert any(line.startswith("hook-forward: ") for line in result.readings)
    assert any(line.startswith("lane-mirror: ") for line in result.readings)


@pytest.mark.parametrize(
    ("deployment", "subject", "other"),
    [(_HOOK, "hook-forward", "lane-mirror"), (_MIRROR, "lane-mirror", "hook-forward")],
)
def test_a_planted_old_build_alarms_for_that_workload_only(
    tmp_path: Path,
    lab: tuple[_Lab, str],
    deployment: str,
    subject: str,
    other: str,
) -> None:
    state, url = lab
    assert state.watched is not None
    state.watched[deployment] = (1, _PLANTED_OLD)
    result = _run(tmp_path, url)
    assert result.outcome is EnumDevTagHeartbeatOutcome.ALARM
    [alarm] = result.alarms
    assert alarm.startswith(f"dev-tag-heartbeat:build:{subject}: ")
    assert _PLANTED_OLD in alarm
    assert other not in alarm


def test_a_watched_build_alarms_only_at_the_persistence_bound(
    tmp_path: Path, lab: tuple[_Lab, str]
) -> None:
    state, url = lab
    assert state.watched is not None
    state.watched[_MIRROR] = (1, _PLANTED_OLD)
    first = _run(tmp_path, url, persist_runs=2, write=True)
    second = _run(tmp_path, url, persist_runs=2, write=True)
    assert first.outcome is EnumDevTagHeartbeatOutcome.OK
    assert first.reasons == ("waiting:build:lane-mirror: run 1 of 2",)
    assert second.outcome is EnumDevTagHeartbeatOutcome.ALARM


def test_an_unreadable_watched_namespace_is_indeterminate_never_ok(
    tmp_path: Path, lab: tuple[_Lab, str]
) -> None:
    state, url = lab
    state.watched = None
    result = _run(tmp_path, url)
    assert result.outcome is EnumDevTagHeartbeatOutcome.INDETERMINATE
    assert "watched-unreadable:hook-forward" in result.reasons
    assert "watched-unreadable:lane-mirror" in result.reasons


def test_an_unreadable_watched_namespace_does_not_hide_a_lane_behind(
    tmp_path: Path, lab: tuple[_Lab, str]
) -> None:
    state, url = lab
    state.watched = None
    state.lane_tag = _PLANTED_OLD
    result = _run(tmp_path, url)
    assert result.outcome is EnumDevTagHeartbeatOutcome.ALARM
    assert result.alarms[0].startswith("dev-tag-heartbeat:omnimarket: ")


def test_a_watched_deployment_at_zero_replicas_runs_no_build(
    tmp_path: Path, lab: tuple[_Lab, str]
) -> None:
    state, url = lab
    assert state.watched is not None
    state.watched[_MIRROR] = (0, _PLANTED_OLD)
    result = _run(tmp_path, url)
    assert result.outcome is EnumDevTagHeartbeatOutcome.OK


@pytest.mark.parametrize("tag", [_PLANTED_OLD, _NEW])
def test_a_registry_that_is_down_does_not_stop_the_watch(
    tmp_path: Path, lab: tuple[_Lab, str], tag: str
) -> None:
    """A watched build's age comes from its own tag, so it is judged without the registry."""
    state, url = lab
    state.registry_up = False
    assert state.watched is not None
    state.watched[_HOOK] = (1, tag)
    result = _run(tmp_path, url)
    expected = (
        EnumDevTagHeartbeatOutcome.ALARM
        if tag == _PLANTED_OLD
        else EnumDevTagHeartbeatOutcome.INDETERMINATE
    )
    assert result.outcome is expected
