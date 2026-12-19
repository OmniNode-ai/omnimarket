# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27910: a runtime's delegation terminals go to the cloud door, only its own tenant's, each under its own topic."""

from __future__ import annotations

import base64
import json
import uuid
from pathlib import Path
from typing import Any

import pytest

from omnimarket.models.hook_cloud_send.model_hook_cloud_send import ModelIngestReply
from omnimarket.models.overlay_documents.model_delegation_cloud_forward_overlay import (
    ModelDelegationCloudForwardOverlay,
)
from omnimarket.nodes.node_delegation_cloud_forward_effect.handlers.handler_delegation_cloud_forward import (
    HandlerDelegationCloudForward,
    record_tenant,
    terminal_key,
    topic_spool,
)
from omnimarket.nodes.node_delegation_cloud_forward_effect.models.model_delegation_cloud_forward import (
    ModelDelegationCloudForwardOutcome,
)
from omnimarket.nodes.node_delegation_cloud_forward_effect.runtime_delegation_cloud_forward_tick import (
    run_tick,
    spool_dir_of,
)
from omnimarket.nodes.node_hook_cloud_forward_effect.adapters.adapter_kafka_source import (
    HookSourceError,
)
from omnimarket.nodes.node_hook_cloud_forward_effect.models.model_hook_cloud_forward import (
    ModelSourceRead,
    ModelSourceRecord,
)
from omnimarket.nodes.node_hook_cloud_send_effect.adapters.adapter_settings_source import (
    SettingsSource,
)

pytestmark = pytest.mark.unit

COMPLETED = "onex.evt.omnibase-infra.delegation-completed.v1"
FAILED = "onex.evt.omnibase-infra.delegation-failed.v1"
MINE = "820272f9-4aaf-5add-a2df-0af942852ab2"
OTHER = "bcbc964b-f764-4c3d-8eab-b2ad9ddf0db9"
DOOR = "https://door.example/v1/gateway/batch-ingest"
NOW = 1_800_000_000.0


def _forward(**overrides: object) -> ModelDelegationCloudForwardOverlay:
    values: dict[str, object] = {
        "source_bootstrap": "runtime:19092",
        "source_topics": [COMPLETED, FAILED],
        "tenant_id": MINE,
        "endpoint": DOOR,
        "token_ref": "env:GATEWAY_INGEST_TOKEN",
    }
    values.update(overrides)
    return ModelDelegationCloudForwardOverlay.model_validate(values)


def _terminal(
    envelope_tenant: str | None,
    payload_tenant: str | None = None,
    model: str = "Muse-Glimmer-1.5-30B",
) -> bytes:
    payload: dict[str, Any] = {
        "correlation_id": str(uuid.uuid4()),
        "model_name": model,
        "task_type": "research",
    }
    if payload_tenant is not None:
        payload["tenant_id"] = payload_tenant
    document: dict[str, Any] = {
        "envelope_id": str(uuid.uuid4()),
        "correlation_id": payload["correlation_id"],
        "payload": payload,
    }
    if envelope_tenant is not None:
        document["tenant_id"] = envelope_tenant
    return json.dumps(document).encode()


def _read(values: list[bytes], first_offset: int = 10) -> ModelSourceRead:
    return ModelSourceRead(
        records=tuple(
            ModelSourceRecord(
                partition=0, offset=first_offset + i, timestamp_ms=0, value=value
            )
            for i, value in enumerate(values)
        ),
        next_offsets={0: first_offset + len(values)},
    )


class _Source:
    """Answers each topic's reads from its own queue."""

    def __init__(self, reads: dict[str, list[ModelSourceRead | Exception]]) -> None:
        self.reads = reads
        self.calls: list[tuple[str, dict[int, int] | None, int]] = []

    def read(
        self,
        topic: str,
        positions: dict[int, int] | None,
        start_ms: int,
        max_records: int,
    ) -> ModelSourceRead:
        self.calls.append((topic, positions, start_ms))
        queue = self.reads.get(topic, [])
        answer = queue.pop(0) if queue else ModelSourceRead()
        if isinstance(answer, Exception):
            raise answer
        return answer


class _Transport:
    def __init__(self, status: int = 202) -> None:
        self.status = status
        self.bodies: list[dict[str, Any]] = []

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
        return "runtime-token"

    def invalidate(self) -> None:
        return None


def _tick(
    tmp_path: Path,
    source: _Source,
    transport: _Transport,
    *,
    forward: ModelDelegationCloudForwardOverlay | None = None,
) -> ModelDelegationCloudForwardOutcome:
    settings = forward or _forward()
    return run_tick(
        tmp_path,
        5.0,
        forward_source=SettingsSource(
            lambda: None,
            lambda: settings.model_dump(mode="json"),
            ModelDelegationCloudForwardOverlay,
            "delegation_cloud_forward",
        ),
        make_source=lambda _forward: source,
        transport=transport,
        token=_Token(),
        clock=lambda: NOW,
        sleep=lambda _s: None,
    )


def _posted(transport: _Transport) -> list[tuple[str, bytes, str]]:
    return [
        (
            str(record["topic"]),
            base64.b64decode(str(record["value"])),
            base64.b64decode(str(record["key"])).decode(),
        )
        for body in transport.bodies
        for record in body["records"]
    ]


@pytest.mark.parametrize(
    ("envelope", "payload", "expected"),
    [
        (MINE, None, MINE),
        (None, MINE, MINE),
        (MINE, MINE, MINE),
        (MINE.upper(), MINE, MINE),
        (MINE, OTHER, None),
        (None, None, None),
        ("", None, None),
    ],
)
def test_a_terminal_names_one_tenant_or_none(
    envelope: str | None, payload: str | None, expected: str | None
) -> None:
    assert record_tenant(json.loads(_terminal(envelope, payload))) == expected


def test_intake_keeps_only_the_named_tenant_byte_for_byte(tmp_path: Path) -> None:
    mine = _terminal(MINE, MINE)
    read = _read(
        [
            _terminal(OTHER, OTHER),
            mine,
            _terminal(None, None),
            _terminal(MINE, OTHER),
            b"not json",
        ]
    )
    intake = HandlerDelegationCloudForward().intake(
        tmp_path, read, COMPLETED, uuid.UUID(MINE)
    )
    assert (
        intake.kept,
        intake.other_tenant,
        intake.unattributed,
        intake.unreadable,
    ) == (
        1,
        1,
        2,
        1,
    )
    outbox = topic_spool(tmp_path, COMPLETED).outbox
    assert [p.read_bytes() for p in outbox.pending(10)] == [mine]
    assert topic_spool(tmp_path, COMPLETED).read_offsets(COMPLETED) == {0: 15}


def test_each_terminal_goes_to_the_door_under_its_own_topic_keyed_by_its_envelope(
    tmp_path: Path,
) -> None:
    done = _terminal(MINE)
    failed = _terminal(None, MINE)
    transport = _Transport()
    outcome = _tick(
        tmp_path,
        _Source(
            {
                COMPLETED: [_read([done, _terminal(OTHER)])],
                FAILED: [_read([failed])],
            }
        ),
        transport,
    )
    assert (outcome.sent, outcome.other_tenant, outcome.outbox) == (2, 1, 0)
    assert _posted(transport) == [
        (COMPLETED, done, terminal_key(done)),
        (FAILED, failed, terminal_key(failed)),
    ]
    assert all(t != _terminal(OTHER) for _, t, _ in _posted(transport))


def test_another_tenants_run_is_never_posted(tmp_path: Path) -> None:
    transport = _Transport()
    outcome = _tick(
        tmp_path,
        _Source({COMPLETED: [_read([_terminal(OTHER, OTHER), _terminal(OTHER)])]}),
        transport,
    )
    assert (outcome.sent, outcome.other_tenant) == (0, 2)
    assert transport.bodies == []


def test_a_door_outage_keeps_every_terminal_on_disk(tmp_path: Path) -> None:
    outcome = _tick(
        tmp_path, _Source({COMPLETED: [_read([_terminal(MINE)])]}), _Transport(503)
    )
    assert (outcome.sent, outcome.outbox) == (0, 1)
    again = _tick(tmp_path, _Source({}), _Transport())
    assert (again.sent, again.outbox) == (1, 0)


def test_a_topic_the_broker_refuses_does_not_stop_the_other(tmp_path: Path) -> None:
    transport = _Transport()
    outcome = _tick(
        tmp_path,
        _Source(
            {
                COMPLETED: [HookSourceError("not authorized")],
                FAILED: [_read([_terminal(MINE)])],
            }
        ),
        transport,
    )
    assert outcome.sent == 1
    assert "not authorized" in outcome.detail


def test_a_saved_offset_is_where_the_next_tick_reads(tmp_path: Path) -> None:
    source = _Source({COMPLETED: [_read([_terminal(MINE)])]})
    _tick(tmp_path, source, _Transport(), forward=_forward(source_topics=[COMPLETED]))
    _tick(tmp_path, source, _Transport(), forward=_forward(source_topics=[COMPLETED]))
    assert [positions for _, positions, _ in source.calls] == [None, {0: 11}]
    assert source.calls[0][2] == int((NOW - 86_400) * 1000)


def test_unconfigured_settings_read_and_send_nothing(tmp_path: Path) -> None:
    source = _Source({})
    outcome = _tick(
        tmp_path, source, _Transport(), forward=ModelDelegationCloudForwardOverlay()
    )
    assert outcome.state == "unconfigured"
    assert "tenant_id" in outcome.detail
    assert source.calls == []


def test_settings_refuse_a_tenant_prefixed_source_topic() -> None:
    with pytest.raises(ValueError, match="canonical"):
        _forward(source_topics=["tenant-operator-mac." + COMPLETED])


def test_the_spool_lives_under_the_units_state_directory() -> None:
    assert spool_dir_of(Path("/srv/state")) == Path("/srv/state/spool")
    with pytest.raises(RuntimeError):
        spool_dir_of(Path("$OMNI_HOME/state"))
