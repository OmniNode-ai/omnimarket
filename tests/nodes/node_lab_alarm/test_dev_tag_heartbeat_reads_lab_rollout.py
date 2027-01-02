# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The dev-tag heartbeat reads the records the lab Kubernetes dev build and rollout write.

The build writes a tag per image into the lab registry; the rollout writes the image of each dev
Deployment. A Deployment on the newest tag reads current; one on an older tag reads behind, and
alarms once the first tag it has not taken is older than the overlay's bound. A registry or a
Deployment list that cannot be read is INDETERMINATE, never OK and never ALARM.

Everything runs through the runtime-backend builder: a local HTTP server stands for the registry
and the cluster API, and a local command stands for a kubectl that prints the Deployment list.
"""

from __future__ import annotations

import http.server
import json
import sys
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

_EXAMPLE = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_lab_alarm/overlay.example.yaml"
)
_NOW = datetime(2026, 12, 22, 13, 0, tzinfo=UTC)
_IMAGE = "lab/omninode-runtime"
_OLD = "20261222T093004Z-aaaaaaaa"
_MID = "20261222T120000Z-bbbbbbbb"
_NEW = "20261222T125000Z-cccccccc"


class _Lab:
    """What the fake registry and cluster API answer."""

    def __init__(self) -> None:
        self.tags: list[str] = [_OLD, _NEW]
        self.deployments: dict[str, tuple[int, str]] = {"omninode-runtime": (1, _NEW)}
        self.authorization: list[str] = []

    def watched_document(self) -> dict[str, Any]:
        """The watched workloads of the old-build watch, on a current build."""
        image = f"registry.example:5000/{_IMAGE}:{_NEW}"
        return {
            "items": [
                {
                    "metadata": {"name": name},
                    "spec": {"template": {"spec": {"containers": [{"image": image}]}}},
                }
                for name in ("hook-forward", "lane-mirror-capacity-a")
            ]
        }

    def document(self) -> dict[str, Any]:
        return {
            "items": [
                {
                    "metadata": {"name": name},
                    "spec": {
                        "replicas": replicas,
                        "template": {
                            "spec": {
                                "containers": [
                                    {"image": f"registry.example:5000/{_IMAGE}:{tag}"}
                                ]
                            }
                        },
                    },
                }
                for name, (replicas, tag) in self.deployments.items()
            ]
        }


@pytest.fixture
def lab() -> Iterator[tuple[_Lab, str]]:
    state = _Lab()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path == f"/v2/{_IMAGE}/tags/list":
                body = {"tags": state.tags}
            elif self.path == "/apis/apps/v1/namespaces/example-dev/deployments":
                state.authorization.append(self.headers.get("Authorization", ""))
                body = state.document()
            elif self.path == "/apis/apps/v1/namespaces/lab-mac-jobs/deployments":
                state.authorization.append(self.headers.get("Authorization", ""))
                body = state.watched_document()
            else:
                self.send_error(404)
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


def _overlay(
    tmp_path: Path, base_url: str, *, source: dict[str, object]
) -> ModelLabAlarmOverlay:
    raw = yaml.safe_load(_EXAMPLE.read_text(encoding="utf-8"))
    raw["bus"]["backend"] = "runtime"
    raw.pop("alarm_delivery", None)
    raw["dev_tag_heartbeat"] = {
        "lab_record": {
            "registry_url": base_url,
            "image_repository": _IMAGE,
            "source_repository": "omnimarket",
            "deployments": ["omninode-runtime"],
            **source,
        },
        "repositories": ["omnimarket"],
        "max_age_seconds": 1800,
        "timeout_seconds": 10,
        "persistence": {
            "persist_runs": 1,
            "streak_path": str(tmp_path / "streaks.json"),
        },
    }
    return ModelLabAlarmOverlay.model_validate(raw)


def _command_source(tmp_path: Path, state: _Lab) -> dict[str, object]:
    """A ``workloads_command`` that prints the Deployment list, as ``kubectl get deployments -o json``."""
    listing = tmp_path / "deployments.json"
    listing.write_text(json.dumps(state.document()), encoding="utf-8")
    return {
        "workloads_command": [
            sys.executable,
            "-c",
            "import sys; print(open(sys.argv[1]).read())",
            str(listing),
        ]
    }


def _run(overlay: ModelLabAlarmOverlay) -> ModelDevTagHeartbeatResult:
    assert overlay.dev_tag_heartbeat is not None
    handler = build_dev_tag_heartbeat_handler(
        overlay, overlay.dev_tag_heartbeat, lambda: _NOW
    )
    return handler.handle(
        ModelDevTagHeartbeatCommand(correlation_id="lab-record-1", write=False)
    )


def test_a_deployment_on_the_newest_built_tag_reads_current(
    tmp_path: Path, lab: tuple[_Lab, str]
) -> None:
    state, url = lab
    result = _run(_overlay(tmp_path, url, source=_command_source(tmp_path, state)))
    assert result.outcome is EnumDevTagHeartbeatOutcome.OK
    assert result.readings == ("omnimarket: current",)
    assert result.reasons == ()


def test_a_newer_tag_inside_the_bound_reads_behind_without_alarming(
    tmp_path: Path, lab: tuple[_Lab, str]
) -> None:
    state, url = lab
    state.deployments = {"omninode-runtime": (1, _OLD)}
    result = _run(_overlay(tmp_path, url, source=_command_source(tmp_path, state)))
    assert result.outcome is EnumDevTagHeartbeatOutcome.OK
    assert result.readings == ("omnimarket: behind",)


def test_behind_is_aged_from_the_first_tag_not_taken_and_alarms(
    tmp_path: Path, lab: tuple[_Lab, str]
) -> None:
    """A build every few minutes must not keep a stuck lane young: the age is the oldest untaken tag's."""
    state, url = lab
    state.tags = [_OLD, _MID, _NEW]
    state.deployments = {"omninode-runtime": (1, _OLD)}
    result = _run(_overlay(tmp_path, url, source=_command_source(tmp_path, state)))
    assert result.outcome is EnumDevTagHeartbeatOutcome.ALARM
    assert result.readings == ("omnimarket: behind",)
    [alarm] = result.alarms
    assert alarm.startswith("dev-tag-heartbeat:omnimarket: ")
    assert _NEW in alarm
    assert _OLD in alarm
    assert "behind for 3600s" in alarm


def test_the_cluster_api_is_read_with_the_mounted_token(
    tmp_path: Path, lab: tuple[_Lab, str]
) -> None:
    state, url = lab
    token = tmp_path / "token"
    token.write_text("example-token\n", encoding="utf-8")
    source: dict[str, object] = {
        "cluster_api": {
            "url": url,
            "namespace": "example-dev",
            "token_path": str(token),
        }
    }
    result = _run(_overlay(tmp_path, url, source=source))
    assert result.outcome is EnumDevTagHeartbeatOutcome.OK
    assert result.readings == (
        "hook-forward: current build",
        "lane-mirror: current build",
        "omnimarket: current",
    )
    assert state.authorization == ["Bearer example-token"] * 3


@pytest.mark.parametrize(
    "broken",
    [
        "registry",
        "no-build-tag",
        "command",
        "deployment-absent",
        "zero-replicas",
        "tag",
    ],
)
def test_a_source_that_cannot_be_read_is_indeterminate(
    tmp_path: Path, lab: tuple[_Lab, str], broken: str
) -> None:
    state, url = lab
    registry_url = url
    if broken == "registry":
        registry_url = f"{url}/no-such-registry"
    if broken == "no-build-tag":
        state.tags = ["latest"]
    if broken == "deployment-absent":
        state.deployments = {"another": (1, _NEW)}
    if broken == "zero-replicas":
        state.deployments = {"omninode-runtime": (0, _NEW)}
    if broken == "tag":
        state.deployments = {"omninode-runtime": (1, "latest")}
    source = _command_source(tmp_path, state)
    if broken == "command":
        source = {"workloads_command": [sys.executable, "-c", "raise SystemExit(1)"]}
    result = _run(_overlay(tmp_path, registry_url, source=source))
    assert result.outcome is EnumDevTagHeartbeatOutcome.INDETERMINATE
    assert result.reasons == ("heartbeat-unreadable",)
    assert result.alarms == ()


def test_an_overlay_naming_both_the_agent_and_the_lab_record_is_refused(
    tmp_path: Path,
) -> None:
    raw = yaml.safe_load(_EXAMPLE.read_text(encoding="utf-8"))
    raw["dev_tag_heartbeat"]["lab_record"] = {
        "registry_url": "http://registry.example:5000",
        "image_repository": _IMAGE,
        "source_repository": "omnimarket",
        "deployments": ["omninode-runtime"],
        "workloads_command": ["true"],
    }
    with pytest.raises(ValueError, match="exactly one"):
        ModelLabAlarmOverlay.model_validate(raw)
