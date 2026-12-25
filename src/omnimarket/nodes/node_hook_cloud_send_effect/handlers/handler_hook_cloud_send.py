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

The route decides the spool's accepting marker: ``direct`` keeps it, so the hook journal links every new
hook event here; ``via-lab`` and ``off`` remove it. Under ``via-lab`` the lab forwarder
(node_hook_cloud_forward_effect) carries each new event from the lab broker, and this sender still drains
what the spool took while the route was ``direct``, so a switch strands nothing; under ``off`` nothing is sent.
"""

from __future__ import annotations

import base64
import json
import logging
from collections.abc import Callable
from pathlib import Path

from omnimarket.models.hook_cloud_send.model_hook_cloud_send import (
    EnumHookCloudSendState,
    ModelHookCloudSendOutcome,
    ProtocolIngestToken,
    ProtocolIngestTransport,
)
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
from omnimarket.nodes.node_hook_cloud_send_effect.adapters.adapter_ingest_https import (
    IngestTokenUnavailableError,
)

logger = logging.getLogger(__name__)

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
        key_of: Callable[[bytes], str] = hook_event_key,
    ) -> None:
        self._spool = spool
        self._transport = transport
        self._token = token
        self._key_of = key_of

    def apply_route(self, settings: ModelHookCloudCaptureOverlay) -> None:
        """Keep the spool's accepting marker as the route says: only direct has the hook journal link events here."""
        if settings.route is EnumHookCloudRoute.DIRECT:
            self._spool.set_accepting(settings.route.value)
        else:
            self._spool.clear_accepting()

    def drain_once(
        self, settings: ModelHookCloudCaptureOverlay
    ) -> ModelHookCloudSendOutcome:
        self.apply_route(settings)
        endpoint, token_ref, topic = (
            settings.endpoint,
            settings.token_ref,
            settings.topic,
        )
        if settings.route is EnumHookCloudRoute.OFF:
            return ModelHookCloudSendOutcome(
                state=EnumHookCloudSendState.HELD,
                kept=self._spool.depth(),
                detail="route off sends nothing",
            )
        if endpoint is None or token_ref is None or topic is None:
            if settings.route is EnumHookCloudRoute.DIRECT:
                raise ValueError("route direct needs endpoint, token_ref and topic")
            return ModelHookCloudSendOutcome(
                state=EnumHookCloudSendState.HELD,
                kept=self._spool.depth(),
                detail="route via-lab names no door for what the spool took before the switch",
            )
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
            logger.info("phase: token read")
            door_token = self._token.token(token_ref)
            logger.info("phase: post")
            reply = self._transport.post(
                endpoint,
                door_token,
                body,
                settings.request_timeout_seconds,
            )
        except IngestTokenUnavailableError as exc:
            # The adapter's message names the reference and the class of failure, never a value.
            logger.warning("no door token: %s", exc)
            return self._kept(batch, parked, None, f"no door token: {exc}")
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
                key = self._key_of(raw)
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
