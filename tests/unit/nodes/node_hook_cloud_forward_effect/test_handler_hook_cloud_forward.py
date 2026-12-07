# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27000 phase 2: the lab forwarder carries a machine's hook events to the door while its route is via-lab."""

from __future__ import annotations

import base64
import json
import os
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest

from omnimarket.models.overlay_documents.model_hook_cloud_capture_overlay import (
    ModelHookCloudCaptureOverlay,
)
from omnimarket.models.overlay_documents.model_hook_cloud_forward_overlay import (
    ModelHookCloudForwardOverlay,
)
from omnimarket.nodes.node_hook_cloud_forward_effect.adapters.adapter_forward_spool import (
    ForwardSpool,
)
from omnimarket.nodes.node_hook_cloud_forward_effect.adapters.adapter_kafka_source import (
    HookSourceError,
)
from omnimarket.nodes.node_hook_cloud_forward_effect.handlers.handler_hook_cloud_forward import (
    HandlerHookCloudForward,
    lab_event_key,
)
from omnimarket.nodes.node_hook_cloud_forward_effect.models.model_hook_cloud_forward import (
    ModelSourceRead,
    ModelSourceRecord,
)
from omnimarket.nodes.node_hook_cloud_forward_effect.runtime_hook_cloud_forward_tick import (
    default_spool_dir,
    run_tick,
)
from omnimarket.nodes.node_hook_cloud_send_effect.adapters.adapter_ingest_https import (
    IngestTokenUnavailableError,
    RefIngestToken,
)
from omnimarket.nodes.node_hook_cloud_send_effect.adapters.adapter_settings_source import (
    HookCloudSettingsSource,
    SettingsSource,
)
from omnimarket.nodes.node_hook_cloud_send_effect.models.model_hook_cloud_send import (
    ModelIngestReply,
)

pytestmark = pytest.mark.unit

MAC = "dev-machine.example"
LAB_TOPIC = "onex.evt.omniclaude.hook-event.v1"
CLOUD_TOPIC = "onex.evt.omniclaude.tool-executed.v1"
DOOR = "https://door.example/v1/gateway/batch-ingest"
NOW = 1_800_000_000.0


def _forward(**overrides: object) -> ModelHookCloudForwardOverlay:
    values: dict[str, object] = {
        "source_bootstrap": "lab:19092",
        "source_topic": LAB_TOPIC,
        "source_hosts": [MAC],
        "grace_seconds": 300,
        "endpoint": DOOR,
        "token_ref": "env:GATEWAY_INGEST_TOKEN",
        "topic": CLOUD_TOPIC,
    }
    values.update(overrides)
    return ModelHookCloudForwardOverlay.model_validate(values)


def _machine(route: str) -> dict[str, object]:
    """The machine's whole hook_cloud_capture document, as the store holds it."""
    return {
        "route": route,
        "endpoint": DOOR,
        "token_ref": "env:GATEWAY_INGEST_TOKEN",
        "topic": CLOUD_TOPIC,
    }


def _event(host: str, at: float, content: str = "echo hi") -> bytes:
    document = {
        "event_id": str(uuid.uuid4()),
        "host": host,
        "hook_event_name": "PreToolUse",
        "emitted_at": datetime.fromtimestamp(at, UTC)
        .isoformat()
        .replace("+00:00", "Z"),
        "payload": {"tool_input": {"command": content}},
    }
    return json.dumps(document).encode()


def _read(values: list[bytes], first_offset: int = 100) -> ModelSourceRead:
    records = tuple(
        ModelSourceRecord(
            partition=0, offset=first_offset + i, timestamp_ms=0, value=value
        )
        for i, value in enumerate(values)
    )
    return ModelSourceRead(
        records=records, next_offsets={0: first_offset + len(values)}
    )


class _Source:
    def __init__(self, reads: list[ModelSourceRead | Exception]) -> None:
        self.reads = reads
        self.calls: list[tuple[dict[int, int] | None, int]] = []

    def read(
        self,
        topic: str,
        positions: dict[int, int] | None,
        start_ms: int,
        max_records: int,
    ) -> ModelSourceRead:
        self.calls.append((positions, start_ms))
        answer = self.reads.pop(0) if self.reads else ModelSourceRead()
        if isinstance(answer, Exception):
            raise answer
        return answer


class _Transport:
    def __init__(self, status: int = 202) -> None:
        self.status = status
        self.bodies: list[dict[str, object]] = []

    def post(
        self, url: str, token: str, body: bytes, timeout_s: float
    ) -> ModelIngestReply:
        document = json.loads(body)
        self.bodies.append(document)
        if self.status == 202:
            return ModelIngestReply(
                status=202, body={"published": len(document["records"])}
            )
        return ModelIngestReply(status=self.status, body={"error": "down"})


class _Token:
    def token(self, token_ref: str) -> str:
        return "lab-token"

    def invalidate(self) -> None:
        return None


def _tick(
    tmp_path: Path,
    route: str,
    source: _Source,
    transport: _Transport,
    *,
    now: float = NOW,
    forward: ModelHookCloudForwardOverlay | None = None,
) -> object:
    settings = forward or _forward()
    return run_tick(
        tmp_path,
        5.0,
        forward_source=SettingsSource(
            lambda: None,
            lambda: settings.model_dump(mode="json"),
            ModelHookCloudForwardOverlay,
            "hook_cloud_forward",
        ),
        route_source=HookCloudSettingsSource(lambda: _machine(route), lambda: None),
        make_source=lambda _forward: source,
        transport=transport,
        token=_Token(),
        clock=lambda: now,
        sleep=lambda _s: None,
    )


def _sent_values(transport: _Transport) -> list[bytes]:
    return [
        base64.b64decode(str(record["value"]))
        for body in transport.bodies
        for record in body["records"]  # type: ignore[union-attr]
    ]


def test_intake_keeps_only_the_named_hosts_byte_for_byte(tmp_path: Path) -> None:
    spool = ForwardSpool(tmp_path)
    mine = _event(MAC, NOW)
    read = _read([_event("other-machine.example", NOW), mine, b"not json"])
    kept, unreadable = HandlerHookCloudForward(spool).intake(read, LAB_TOPIC, (MAC,))
    assert (kept, unreadable) == (1, 1)
    assert [p.read_bytes() for p in spool.held()] == [mine]
    assert spool.read_offsets(LAB_TOPIC) == {0: 103}


def test_a_reread_after_a_crash_writes_the_same_record_once(tmp_path: Path) -> None:
    spool = ForwardSpool(tmp_path)
    read = _read([_event(MAC, NOW)])
    handler = HandlerHookCloudForward(spool)
    handler.intake(read, LAB_TOPIC, (MAC,))
    (tmp_path / "offsets.json").unlink()  # killed before the offsets were saved
    handler.intake(read, LAB_TOPIC, (MAC,))
    assert len(spool.held()) == 1


def test_via_lab_sends_each_value_unchanged_keyed_by_the_hook_event_id(
    tmp_path: Path,
) -> None:
    values = [_event(MAC, NOW - 5), _event(MAC, NOW - 1, content="ls -la")]
    transport = _Transport()
    outcome = _tick(
        tmp_path,
        "via-lab",
        _Source([_read([*values, _event("other-machine.example", NOW)])]),
        transport,
    )
    assert outcome.sent == 2  # type: ignore[attr-defined]
    assert _sent_values(transport) == values
    records = transport.bodies[0]["records"]
    keys = [base64.b64decode(str(r["key"])).decode() for r in records]  # type: ignore[union-attr]
    assert keys == [lab_event_key(v) for v in values]
    assert [r["topic"] for r in records] == [CLOUD_TOPIC, CLOUD_TOPIC]  # type: ignore[union-attr]
    assert ForwardSpool(tmp_path).outbox.depth() == 0


def test_a_door_outage_keeps_every_released_record_on_disk(tmp_path: Path) -> None:
    down = _Transport(status=503)
    outcome = _tick(tmp_path, "via-lab", _Source([_read([_event(MAC, NOW)])]), down)
    assert outcome.sent == 0  # type: ignore[attr-defined]
    assert outcome.outbox == 1  # type: ignore[attr-defined]
    up = _Transport()
    again = _tick(tmp_path, "via-lab", _Source([]), up, now=NOW + 60)
    assert again.sent == 1  # type: ignore[attr-defined]
    assert ForwardSpool(tmp_path).outbox.depth() == 0


def test_route_direct_sends_nothing_and_prunes_past_the_grace(tmp_path: Path) -> None:
    transport = _Transport()
    old, recent = _event(MAC, NOW - 400), _event(MAC, NOW - 10)
    outcome = _tick(tmp_path, "direct", _Source([_read([old, recent])]), transport)
    assert transport.bodies == []
    assert (outcome.pruned, outcome.held) == (1, 1)  # type: ignore[attr-defined]


def test_a_switch_to_via_lab_sends_the_grace_held_while_direct(
    tmp_path: Path,
) -> None:
    before = _event(MAC, NOW - 30)
    _tick(tmp_path, "direct", _Source([_read([before])]), _Transport())
    transport = _Transport()
    _tick(tmp_path, "via-lab", _Source([]), transport, now=NOW + 5)
    assert _sent_values(transport) == [before]


def test_a_switch_back_to_direct_still_sends_events_inside_the_grace(
    tmp_path: Path,
) -> None:
    _tick(tmp_path, "via-lab", _Source([]), _Transport())
    after = _event(MAC, NOW + 100)  # the machine had not switched back yet
    late = _event(MAC, NOW + 400)  # well past the grace: the machine sends it
    transport = _Transport()
    outcome = _tick(
        tmp_path, "direct", _Source([_read([after, late])]), transport, now=NOW + 120
    )
    assert _sent_values(transport) == [after]
    assert outcome.held == 1  # type: ignore[attr-defined]


def test_route_off_sends_nothing(tmp_path: Path) -> None:
    transport = _Transport()
    outcome = _tick(tmp_path, "off", _Source([_read([_event(MAC, NOW)])]), transport)
    assert transport.bodies == []
    assert outcome.state == "held"  # type: ignore[attr-defined]


def test_an_unread_broker_still_drains_the_outbox_and_keeps_the_offsets(
    tmp_path: Path,
) -> None:
    _tick(tmp_path, "via-lab", _Source([_read([_event(MAC, NOW)])]), _Transport(503))
    offsets = (tmp_path / "offsets.json").read_text()
    transport = _Transport()
    outcome = _tick(
        tmp_path, "via-lab", _Source([HookSourceError("broker down")]), transport
    )
    assert outcome.sent == 1  # type: ignore[attr-defined]
    assert "broker down" in outcome.detail  # type: ignore[attr-defined]
    assert (tmp_path / "offsets.json").read_text() == offsets


def test_saved_offsets_are_where_the_next_read_starts(tmp_path: Path) -> None:
    source = _Source([_read([_event(MAC, NOW)], first_offset=7)])
    _tick(tmp_path, "via-lab", source, _Transport())
    _tick(tmp_path, "via-lab", source, _Transport())
    assert source.calls[0][0] is None
    assert source.calls[0][1] == int((NOW - 300) * 1000)
    assert source.calls[1][0] == {0: 8}


def test_an_unconfigured_forwarder_reads_nothing(tmp_path: Path) -> None:
    source = _Source([_read([_event(MAC, NOW)])])
    outcome = _tick(
        tmp_path,
        "via-lab",
        source,
        _Transport(),
        forward=ModelHookCloudForwardOverlay(),
    )
    assert outcome.state == "unconfigured"  # type: ignore[attr-defined]
    assert source.calls == []


def test_the_forward_settings_hold_references_never_secrets() -> None:
    with pytest.raises(ValueError, match="token_ref"):
        _forward(token_ref="the-token-itself")
    half_login = _forward(source_sasl_username_env="DEV_KAFKA_SASL_USERNAME")
    assert half_login.missing() == ("source_sasl_password_env",)


def test_a_file_token_reference_reads_an_owner_only_file(tmp_path: Path) -> None:
    secret = tmp_path / ".config" / "onex" / "door.env"
    secret.parent.mkdir(parents=True)
    secret.write_text("OTHER=x\nDOOR_TOKEN=tok-1\n")
    os.chmod(secret, 0o600)
    token = RefIngestToken(environ={}, home=tmp_path)
    assert token.token("file:.config/onex/door.env#DOOR_TOKEN") == "tok-1"
    os.chmod(secret, 0o644)
    with pytest.raises(IngestTokenUnavailableError, match="chmod 600"):
        RefIngestToken(environ={}, home=tmp_path).token(
            "file:.config/onex/door.env#DOOR_TOKEN"
        )
    ModelHookCloudCaptureOverlay(token_ref="file:.config/onex/door.env#DOOR_TOKEN")


def test_the_spool_path_is_absolute_or_refused(tmp_path: Path) -> None:
    own = {"ONEX_HOOK_CLOUD_FORWARD_SPOOL_DIR": str(tmp_path / "fwd")}
    assert default_spool_dir(own) == tmp_path / "fwd"
    state = {"ONEX_STATE_DIR": str(tmp_path)}
    assert default_spool_dir(state) == tmp_path / "hook_cloud_forward"
    with pytest.raises(RuntimeError, match="not an absolute path"):
        default_spool_dir({"ONEX_STATE_DIR": "$OMNI_HOME/.onex_state"})
