# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The delegation window and its history are served from projections, each judged against its own bound (OMN-23391).

Golden chain: a producer publishes its document with its own time, and the publish serves it while it is fresh. Error
chain: a projection older than its bound, or never read, is served as a document that says unread, whatever the local
file holds.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from omnimarket.models.floor_projection import (
    ModelFloorProjectionBundle,
    ModelFloorProjectionDeclaration,
    ModelFloorProjectionEntry,
    ModelFloorProjectionEnvelope,
    ModelFloorProjectionPublishOverlay,
)
from omnimarket.nodes.node_factory_floor_publish_effect.handlers import (
    handler_factory_floor_publish as window_module,
)
from omnimarket.nodes.node_factory_floor_publish_effect.handlers.handler_factory_floor_publish import (
    HandlerFactoryFloorPublish,
    load_runtime,
)
from omnimarket.nodes.node_floor_delegation_history_effect.handlers import (
    handler_floor_delegation_history as history_module,
)
from tests.nodes.node_factory_floor_publish_effect.test_factory_floor_publish import (
    LocalSsh,
    _request,
)

pytestmark = pytest.mark.unit

NOW = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)
WINDOW = {"generated_at": "2027-01-01T11:59:00+00:00", "outcomes": []}


def _bundle(
    path: Path, *, age_s: int, projection_id: str = "delegation_window"
) -> Path:
    entry = ModelFloorProjectionEntry(
        projection_id=projection_id,
        status="read",
        max_age_s=900,
        read_at=NOW,
        as_of=NOW - timedelta(seconds=age_s),
        producer="test",
        payload=WINDOW,
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        ModelFloorProjectionBundle(
            read_at=NOW, entries={projection_id: entry}
        ).model_dump_json(),
        encoding="utf-8",
    )
    return path


def _serve(path: Path) -> tuple[bytes, bool]:
    rt = load_runtime().model_copy(update={"projection_reads_relpath": path.name})
    return HandlerFactoryFloorPublish._delegation_document(
        rt, path.parent, "delegation_window", NOW
    )


def test_a_fresh_projection_is_served(tmp_path: Path) -> None:
    served = _serve(_bundle(tmp_path / "b.json", age_s=60))
    data, fresh = served
    assert fresh
    assert json.loads(data) == WINDOW


def test_a_projection_over_its_bound_is_served_unread(tmp_path: Path) -> None:
    served = _serve(_bundle(tmp_path / "b.json", age_s=901))
    data, fresh = served
    document = json.loads(data)
    assert not fresh
    assert document["status"] == "unread"
    assert "over its 900s bound" in document["reason"]


def test_the_local_window_file_alone_is_not_served(tmp_path: Path) -> None:
    request = _request(tmp_path)
    source = Path(request.home or "") / load_runtime().delegation_relpath
    source.parent.mkdir(parents=True)
    source.write_text(json.dumps(WINDOW), encoding="utf-8")
    result = HandlerFactoryFloorPublish(LocalSsh()).handle(request, environ={})
    assert result.delegation_published is False
    served = json.loads((tmp_path / "site/delegation.json").read_text())
    assert served["status"] == "unread"


def test_the_publish_serves_the_fresh_projection(tmp_path: Path) -> None:
    request = _request(tmp_path)
    home = Path(request.home or "")
    _bundle(home / load_runtime().projection_reads_relpath, age_s=60)
    result = HandlerFactoryFloorPublish(LocalSsh()).handle(
        request.model_copy(update={"now": NOW}), environ={}
    )
    assert result.delegation_published is True
    assert json.loads((tmp_path / "site/delegation.json").read_text()) == WINDOW
    history = json.loads((tmp_path / "site/delegation-history.json").read_text())
    assert history["status"] == "unread"


OVERLAY = ModelFloorProjectionPublishOverlay(
    bus="kafka", bus_lane="lane-x", projection_id="any"
)
READ_WINDOW = {**WINDOW, "status": "read"}


def _capture(
    monkeypatch: pytest.MonkeyPatch, module: object
) -> list[tuple[str, ModelFloorProjectionEnvelope]]:
    sent: list[tuple[str, ModelFloorProjectionEnvelope]] = []

    async def capture(
        overlay: object,
        env: object,
        topic: str,
        envelope: ModelFloorProjectionEnvelope,
    ) -> bool:
        sent.append((topic, envelope))
        return True

    monkeypatch.setattr(module, "publish_with_overlay", capture)
    return sent


def _declare_overlay(monkeypatch: pytest.MonkeyPatch, module: object) -> None:
    def declared(*_args: object, **_kwargs: object) -> object:
        return OVERLAY

    monkeypatch.setattr(module, "load_store_setting", declared)


def test_a_read_window_is_published_with_the_database_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent = _capture(monkeypatch, window_module)
    _declare_overlay(monkeypatch, window_module)
    unsent = HandlerFactoryFloorPublish._publish_window(load_runtime(), READ_WINDOW, {})
    assert unsent == ""
    assert [(t, e.projection_id, e.as_of) for t, e in sent] == [
        (
            "onex.snapshot.projection.floor-delegation-window.v1",
            "delegation_window",
            datetime.fromisoformat(WINDOW["generated_at"]),
        )
    ]


def test_an_unread_window_is_not_published(monkeypatch: pytest.MonkeyPatch) -> None:
    sent = _capture(monkeypatch, window_module)
    _declare_overlay(monkeypatch, window_module)
    unsent = HandlerFactoryFloorPublish._publish_window(
        load_runtime(), {**WINDOW, "status": "unread"}, {}
    )
    assert unsent
    assert sent == []


def test_the_publish_handler_publishes_the_read_window(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sent = _capture(monkeypatch, window_module)
    _declare_overlay(monkeypatch, window_module)

    class FakeHandlerDelegationReport:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        def handle(self, *args: object, **kwargs: object) -> SimpleNamespace:
            return SimpleNamespace(report=READ_WINDOW)

    monkeypatch.setattr(
        window_module, "HandlerDelegationReport", FakeHandlerDelegationReport
    )
    request = _request(tmp_path).model_copy(update={"refresh_delegation": True})
    HandlerFactoryFloorPublish(LocalSsh()).handle(request, environ={})
    assert [(t, e.projection_id) for t, e in sent] == [
        ("onex.snapshot.projection.floor-delegation-window.v1", "delegation_window")
    ]


def test_the_history_document_is_published_with_its_own_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent = _capture(monkeypatch, history_module)
    _declare_overlay(monkeypatch, history_module)
    handler = object.__new__(history_module.HandlerFloorDelegationHistory)
    contract = yaml.safe_load(history_module.OWN_CONTRACT.read_text("utf-8"))
    handler._rt = SimpleNamespace(
        history_projection=ModelFloorProjectionDeclaration.model_validate(
            contract["runtime"]["history_projection"]
        )
    )
    handler._environ = {}
    assert handler._publish(json.dumps({"k": 1}), NOW) == ""
    assert [(t, e.projection_id, e.as_of) for t, e in sent] == [
        (
            "onex.snapshot.projection.floor-delegation-history.v1",
            "delegation_history",
            NOW,
        )
    ]
