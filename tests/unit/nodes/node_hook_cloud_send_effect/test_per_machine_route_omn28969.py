# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28969: a sender takes the route and token reference of its own machine only.

One settings record is read by every machine. A machine the record does not name sends nothing by another
machine's token, keeps every event on disk and raises an alarm.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from omnimarket.models.hook_cloud_send.model_hook_cloud_machine import (
    ModelHookCloudReleaseRequest,
)
from omnimarket.models.hook_cloud_send.model_hook_cloud_send import ModelIngestReply
from omnimarket.models.overlay_documents.model_hook_cloud_capture_overlay import (
    ModelHookCloudCaptureOverlay,
)
from omnimarket.models.overlay_documents.model_hook_cloud_forward_overlay import (
    ModelHookCloudForwardOverlay,
)
from omnimarket.models.overlay_store import ModelOverlayStoreRecord, document_digest
from omnimarket.nodes.node_hook_cloud_forward_effect.adapters.adapter_forward_spool import (
    ForwardSpool,
)
from omnimarket.nodes.node_hook_cloud_forward_effect.handlers.handler_hook_cloud_forward_release import (
    HandlerHookCloudForwardRelease,
)
from omnimarket.nodes.node_hook_cloud_send_effect import (
    runtime_hook_cloud_send_tick as tick,
)
from omnimarket.nodes.node_hook_cloud_send_effect.adapters.adapter_cloud_spool import (
    CLOUD_SPOOL_ACCEPTING,
    CloudSpool,
)
from omnimarket.nodes.node_hook_cloud_send_effect.adapters.adapter_settings_source import (
    HookCloudSettingsSource,
)
from omnimarket.nodes.node_hook_cloud_send_effect.handlers.handler_hook_cloud_send import (
    HandlerHookCloudSend,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import (
    ACTOR,
    LIVE_LOADED_AT,
    build,
)

pytestmark = pytest.mark.unit

FIRST = "machine-one"
SECOND = "machine-two"
FIRST_REF = "env:FIRST_DOOR_TOKEN"
SECOND_REF = "env:SECOND_DOOR_TOKEN"
DOOR = "https://door.example/v1/gateway/batch-ingest"
TOPIC = "onex.evt.omniclaude.tool-executed.v1"

# The shape the store holds today: one route and one token reference, and no machine named.
SHARED_RECORD: dict[str, Any] = {
    "route": "via-lab",
    "endpoint": DOOR,
    "token_ref": FIRST_REF,
    "topic": TOPIC,
}
RECORD_NAMING_FIRST: dict[str, Any] = {
    **SHARED_RECORD,
    "route": "direct",
    "machines": {FIRST: {"route": "direct", "token_ref": FIRST_REF}},
}
RECORD_NAMING_BOTH: dict[str, Any] = {
    **SHARED_RECORD,
    "machines": {
        FIRST: {"route": "direct", "token_ref": FIRST_REF},
        SECOND: {"route": "direct", "token_ref": SECOND_REF},
    },
}


class _Transport:
    def __init__(self) -> None:
        self.tokens: list[str] = []

    def post(
        self, url: str, token: str, body: bytes, timeout_s: float
    ) -> ModelIngestReply:
        self.tokens.append(token)
        return ModelIngestReply(status=202, body={})


class _Token:
    """Returns the reference itself, so a post shows whose reference was used."""

    def __init__(self) -> None:
        self.asked: list[str] = []

    def token(self, token_ref: str) -> str:
        self.asked.append(token_ref)
        return token_ref

    def invalidate(self) -> None:
        return None


def _spool(directory: Path, count: int) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    for i in range(count):
        event_id = str(uuid.uuid4())
        record = {"event_id": event_id, "payload": {"event_id": str(uuid.uuid4())}}
        (directory / f"{i:020d}_{event_id}.json").write_text(json.dumps(record))


def _run(
    directory: Path, record: dict[str, Any] | None, machine: str
) -> tuple[dict[str, object], CloudSpool, _Transport, _Token]:
    spool = CloudSpool(directory)
    transport, refs = _Transport(), _Token()
    summary = tick.run_tick(
        directory,
        100.0,
        source=HookCloudSettingsSource(lambda: record, lambda: None),
        handler=HandlerHookCloudSend(spool=spool, transport=transport, token=refs),
        machine=machine,
    )
    return summary, spool, transport, refs


@pytest.mark.parametrize(
    "record",
    [SHARED_RECORD, RECORD_NAMING_FIRST, None],
    ids=["shared-record", "record-names-another", "no-record"],
)
def test_a_machine_the_record_does_not_name_keeps_its_events_and_alarms(
    tmp_path: Path,
    record: dict[str, Any] | None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _spool(tmp_path, 3)
    summary, spool, transport, refs = _run(tmp_path, record, SECOND)
    assert transport.tokens == []
    assert refs.asked == []
    assert spool.depth() == 3
    assert spool.accepting(), "the journal must go on keeping new events"
    assert summary["last_state"] == "unknown-machine"
    assert summary["machine"] == SECOND
    assert any(
        r.levelname == "ERROR"
        and "ALARM" in r.getMessage()
        and SECOND in r.getMessage()
        for r in caplog.records
    )
    status = json.loads((tmp_path / tick.STATUS_FILENAME).read_text())
    assert status["route"] == "unknown-machine"
    assert status["endpoint"] is None


def test_an_unknown_machine_starts_keeping_events_after_via_lab(
    tmp_path: Path,
) -> None:
    CloudSpool(tmp_path).clear_accepting()
    _run(tmp_path, SHARED_RECORD, SECOND)
    assert (tmp_path / CLOUD_SPOOL_ACCEPTING).exists()


@pytest.mark.parametrize(
    ("machine", "reference"), [(FIRST, FIRST_REF), (SECOND, SECOND_REF)]
)
def test_a_named_machine_sends_by_its_own_token_reference_only(
    tmp_path: Path, machine: str, reference: str
) -> None:
    _spool(tmp_path, 2)
    summary, spool, transport, refs = _run(tmp_path, RECORD_NAMING_BOTH, machine)
    assert refs.asked == [reference]
    assert transport.tokens == [reference]
    assert summary["sent"] == 2
    assert summary["route"] == "direct"
    assert spool.depth() == 0


def test_a_machine_route_off_holds_without_an_alarm(tmp_path: Path) -> None:
    _spool(tmp_path, 1)
    record = {**SHARED_RECORD, "machines": {SECOND: {"route": "off"}}}
    summary, spool, transport, _ = _run(tmp_path, record, SECOND)
    assert summary["last_state"] == "held"
    assert transport.tokens == []
    assert spool.depth() == 1
    assert not spool.accepting()


def test_a_machine_entry_never_borrows_the_shared_token_reference(
    tmp_path: Path,
) -> None:
    record = {**SHARED_RECORD, "machines": {SECOND: {"route": "via-lab"}}}
    _spool(tmp_path, 1)
    summary, spool, transport, refs = _run(tmp_path, record, SECOND)
    assert refs.asked == []
    assert transport.tokens == []
    assert summary["last_state"] == "held"
    assert spool.depth() == 1


@pytest.mark.parametrize(
    "entry",
    [
        {"route": "direct"},
        {"route": "direct", "token_ref": "a-raw-token-value"},
    ],
    ids=["direct-without-reference", "not-a-reference"],
)
def test_a_machine_entry_is_validated(entry: dict[str, str]) -> None:
    with pytest.raises(ValidationError):
        ModelHookCloudCaptureOverlay.model_validate(
            {**SHARED_RECORD, "machines": {SECOND: entry}}
        )


@pytest.mark.parametrize(
    ("state", "code"), [("unknown-machine", 3), ("sent", 0), ("held", 0)]
)
def test_the_tick_process_fails_for_an_unknown_machine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, state: str, code: int
) -> None:
    monkeypatch.setattr(tick, "run_tick", lambda *_a, **_k: {"last_state": state})
    monkeypatch.setenv("ONEX_HOOK_CLOUD_SPOOL_DIR", str(tmp_path / "spool"))
    assert tick.main(["--state-dir", str(tmp_path / "state")]) == code


def test_the_machine_name_is_the_one_the_hook_journal_stamps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("socket.gethostname", lambda: f"{FIRST}.example.test")
    spool = CloudSpool(tmp_path)
    transport, refs = _Transport(), _Token()
    _spool(tmp_path, 1)
    summary = tick.run_tick(
        tmp_path,
        100.0,
        source=HookCloudSettingsSource(lambda: RECORD_NAMING_BOTH, lambda: None),
        handler=HandlerHookCloudSend(spool=spool, transport=transport, token=refs),
    )
    assert summary["machine"] == FIRST
    assert refs.asked == [FIRST_REF]


async def test_the_setter_writes_the_machines_map_and_keeps_the_shared_fields() -> None:
    document: dict[str, Any] = {**SHARED_RECORD, "schema_version": 1}
    live = ModelOverlayStoreRecord(
        overlay_id="hook_cloud_capture",
        digest=document_digest(document),
        document=document,
        source_ref="hook_cloud_capture@abc123",
        loaded_by="loader",
        loaded_at=LIVE_LOADED_AT,
    ).model_dump(mode="json")
    handler, bus, _ = build({"hook_cloud_capture": live})
    machines = {FIRST: {"route": "via-lab", "token_ref": FIRST_REF}}
    await handler.handle(
        ModelOverlaySettingSetRequest.model_validate(
            {
                "overlay_id": "hook_cloud_capture",
                "key": "machines",
                "value": machines,
                "actor": ACTOR,
            }
        )
    )
    written = [json.loads(value) for _topic, _key, value in bus.published]
    stored = next(r for r in written if r.get("overlay_id") == "hook_cloud_capture")
    assert stored["document"] == {**document, "machines": machines}


def _forwarded(directory: Path, host: str) -> ForwardSpool:
    spool = ForwardSpool(directory)
    spool.ensure()
    spool.hold(0, 1, json.dumps({"host": host, "event_id": str(uuid.uuid4())}).encode())
    return spool


@pytest.mark.parametrize(
    ("shared", "own", "released"),
    [
        ("via-lab", None, 1),
        ("direct", "via-lab", 1),
        ("via-lab", "off", 0),
        ("off", None, 0),
    ],
)
def test_the_forwarder_takes_the_route_of_the_host_that_sent_the_event(
    tmp_path: Path, shared: str, own: str | None, released: int
) -> None:
    record = {**SHARED_RECORD, "route": shared}
    if own is not None:
        record["machines"] = {FIRST: {"route": own}}
    capture = ModelHookCloudCaptureOverlay.model_validate(record)
    spool = _forwarded(tmp_path, FIRST)
    out = HandlerHookCloudForwardRelease().handle(
        ModelHookCloudReleaseRequest(
            capture=capture,
            forward=ModelHookCloudForwardOverlay(
                source_hosts=(FIRST,), grace_seconds=300.0
            ),
            spool_dir=spool.directory,
            now=2_000_000_000.0,
        )
    )
    assert out.released == released
    assert out.sending is ((own or shared) != "off")
