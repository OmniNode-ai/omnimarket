# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One drain cycle of the hook cloud sender (OMN-27000).

Takes the oldest records of the cloud spool, up to the batch bounds the settings store holds, and posts
them to the cloud dev batch ingest door as one batch. A record leaves the spool only on the door's
confirmation: every record of a 202, or the ``published`` prefix of a 503. Anything else (a network
error, a 5xx, a refused token) keeps every record for the next cycle. A record the door refuses by name
(a 422 with its index) is parked, with the door's reason, out of the drain and still on disk.

Each record's value is the spooled file's bytes, unchanged: the full hook event the journal wrote, with
no redaction step (RULING 2026-12-06T22:19:23Z). Its key, and its envelope id, is the hook event's own
id, so the cloud topic is read back by the id the hook gave the event.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path

from omnimarket.models.overlay_documents.model_hook_cloud_capture_overlay import (
    EnumHookCloudRoute,
    ModelHookCloudCaptureOverlay,
)
from omnimarket.nodes.node_gateway_batch_ingest_effect.event_identity import (
    derive_event_id,
)
from omnimarket.nodes.node_hook_cloud_send_effect.adapters.adapter_cloud_spool import (
    CloudSpool,
)
from omnimarket.nodes.node_hook_cloud_send_effect.models.model_hook_cloud_send import (
    EnumHookCloudSendState,
    ModelHookCloudSendOutcome,
    ProtocolIngestToken,
    ProtocolIngestTransport,
)

# {"records":[ ... ]} around the comma-joined records.
_BATCH_OVERHEAD = len(b'{"records":[]}')


def hook_event_key(raw: bytes) -> str:
    """The hook event's own id: ``payload.event_id`` of the journal record, else the record's id."""
    document = json.loads(raw)
    if not isinstance(document, dict):
        raise ValueError("record is not a JSON object")
    payload = document.get("payload")
    if isinstance(payload, dict) and isinstance(payload.get("event_id"), str):
        return str(payload["event_id"])
    if isinstance(document.get("event_id"), str):
        return str(document["event_id"])
    raise ValueError("record carries no event id")


def wire_record(topic: str, key: str, raw: bytes) -> dict[str, str]:
    """One door record: base64 key and value, the shared event id, the hook event id as envelope id."""
    key_bytes = key.encode("utf-8")
    return {
        "topic": topic,
        "key": base64.b64encode(key_bytes).decode("ascii"),
        "value": base64.b64encode(raw).decode("ascii"),
        "event_id": derive_event_id(topic, key_bytes, {}, raw),
        "envelope_id": key,
    }


class HandlerHookCloudSend:
    """Drains the cloud spool to the door, one batch per call."""

    def __init__(
        self,
        *,
        spool: CloudSpool,
        transport: ProtocolIngestTransport,
        token: ProtocolIngestToken,
    ) -> None:
        self._spool = spool
        self._transport = transport
        self._token = token

    def apply_route(self, settings: ModelHookCloudCaptureOverlay) -> None:
        """Keep the spool's accepting marker as the route says: off stops the hook journal linking events."""
        if settings.route is EnumHookCloudRoute.OFF:
            self._spool.clear_accepting()
        else:
            self._spool.set_accepting(settings.route.value)

    def drain_once(
        self, settings: ModelHookCloudCaptureOverlay
    ) -> ModelHookCloudSendOutcome:
        self.apply_route(settings)
        if settings.route is not EnumHookCloudRoute.DIRECT:
            return ModelHookCloudSendOutcome(
                state=EnumHookCloudSendState.HELD,
                kept=self._spool.depth(),
                detail=f"route {settings.route.value} sends nothing",
            )
        endpoint, token_ref, topic = (
            settings.endpoint,
            settings.token_ref,
            settings.topic,
        )
        if endpoint is None or token_ref is None or topic is None:
            raise ValueError("route direct needs endpoint, token_ref and topic")
        batch, keys, parked = self._batch(topic, settings)
        if not batch:
            return ModelHookCloudSendOutcome(
                state=EnumHookCloudSendState.IDLE, parked=parked
            )
        body = (
            b'{"records":['
            + b",".join(json.dumps(r, sort_keys=True).encode() for _, r in batch)
            + b"]}"
        )
        try:
            reply = self._transport.post(
                endpoint,
                self._token.token(token_ref),
                body,
                settings.request_timeout_seconds,
            )
        except (OSError, RuntimeError) as exc:
            return self._kept(batch, parked, None, f"no answer: {type(exc).__name__}")
        if reply.status == 202:
            for path, _ in batch:
                self._spool.remove(path)
            return ModelHookCloudSendOutcome(
                state=EnumHookCloudSendState.SENT,
                sent=len(batch),
                parked=parked,
                status=202,
                sent_keys=tuple(keys),
            )
        done = reply.body.get("published")
        if reply.status == 503 and isinstance(done, int) and 0 <= done <= len(batch):
            for path, _ in batch[:done]:
                self._spool.remove(path)
            return ModelHookCloudSendOutcome(
                state=EnumHookCloudSendState.PARTIAL,
                sent=done,
                parked=parked,
                kept=len(batch) - done,
                status=503,
                detail=json.dumps(reply.body, sort_keys=True)[:400],
                sent_keys=tuple(keys[:done]),
            )
        index = reply.body.get("index")
        if reply.status == 422 and isinstance(index, int) and 0 <= index < len(batch):
            reason = str(reply.body.get("error", "refused"))
            self._spool.park(batch[index][0], f"door 422 {reason}")
            return self._kept(batch, parked + 1, 422, reason, kept_less=1)
        if reply.status in (401, 403):
            self._token.invalidate()
        detail = json.dumps(reply.body, sort_keys=True)[:400]
        return self._kept(batch, parked, reply.status, detail)

    def _kept(
        self,
        batch: list[tuple[Path, dict[str, str]]],
        parked: int,
        status: int | None,
        detail: str,
        *,
        kept_less: int = 0,
    ) -> ModelHookCloudSendOutcome:
        return ModelHookCloudSendOutcome(
            state=EnumHookCloudSendState.RETRY,
            parked=parked,
            kept=len(batch) - kept_less,
            status=status,
            detail=detail,
        )

    def _batch(
        self, topic: str, settings: ModelHookCloudCaptureOverlay
    ) -> tuple[list[tuple[Path, dict[str, str]]], list[str], int]:
        """The oldest records that fit the count and byte bounds; unreadable or oversized ones are parked."""
        batch: list[tuple[Path, dict[str, str]]] = []
        keys: list[str] = []
        parked = 0
        size = _BATCH_OVERHEAD
        for path in self._spool.pending(settings.batch_size):
            try:
                raw = path.read_bytes()
                key = hook_event_key(raw)
            except FileNotFoundError:
                continue
            except (OSError, ValueError) as exc:
                self._spool.park(path, f"unreadable: {exc}")
                parked += 1
                continue
            record = wire_record(topic, key, raw)
            record_size = len(json.dumps(record, sort_keys=True)) + 1
            if _BATCH_OVERHEAD + record_size > settings.max_batch_bytes:
                self._spool.park(
                    path, f"too large for one batch: {record_size} bytes on the wire"
                )
                parked += 1
                continue
            if size + record_size > settings.max_batch_bytes:
                break
            size += record_size
            batch.append((path, record))
            keys.append(key)
        return batch, keys, parked


__all__ = ["HandlerHookCloudSend", "hook_event_key", "wire_record"]
