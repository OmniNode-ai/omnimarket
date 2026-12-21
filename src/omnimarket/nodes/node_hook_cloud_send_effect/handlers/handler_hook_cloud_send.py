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
from concurrent.futures import ThreadPoolExecutor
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
    """Drains the cloud spool to the door: per call, up to ``concurrent_posts`` batches posted together."""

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
        groups, parked = self._batches(topic, settings)
        if not groups:
            return ModelHookCloudSendOutcome(
                state=EnumHookCloudSendState.IDLE, parked=parked
            )
        total = sum(len(batch) for batch, _ in groups)
        try:
            token = self._token.token(token_ref)
        except IngestTokenUnavailableError as exc:
            # The message names the secret id, the exit status or the missing field, never a value.
            detail = f"no token: {exc}"
            logger.warning("%s (ref kind %s)", detail, token_ref.partition(":")[0])
            return self._kept_all(total, parked, None, detail)
        except (OSError, RuntimeError) as exc:
            return self._kept_all(
                total, parked, None, f"no answer: {type(exc).__name__}"
            )
        if len(groups) == 1:
            outcomes = [self._post_group(endpoint, token, settings, *groups[0])]
        else:
            # The door publishes a batch's records one after another, so a batch's time grows with its size
            # while its concurrent siblings cost nothing extra (measured 2026-12-21: 8 posts of 25 records in
            # 6.7 s, 1 post of 50 in 19 s). Posts in flight stay at or under the door's per-pod cap of 8.
            with ThreadPoolExecutor(max_workers=len(groups)) as pool:
                outcomes = list(
                    pool.map(
                        lambda group: self._post_group(
                            endpoint, token, settings, *group
                        ),
                        groups,
                    )
                )
        return self._merged(outcomes, parked)

    def _post_group(
        self,
        endpoint: str,
        token: str,
        settings: ModelHookCloudCaptureOverlay,
        batch: list[tuple[Path, dict[str, str]]],
        keys: list[str],
    ) -> ModelHookCloudSendOutcome:
        """Post one batch and settle its records by the door's answer; ``parked`` counts the door's refusals."""
        body = (
            b'{"records":['
            + b",".join(json.dumps(r, sort_keys=True).encode() for _, r in batch)
            + b"]}"
        )
        try:
            reply = self._transport.post(
                endpoint, token, body, settings.request_timeout_seconds
            )
        except (OSError, RuntimeError) as exc:
            return self._kept(batch, 0, None, f"no answer: {type(exc).__name__}")
        if reply.status == 202:
            for path, _ in batch:
                self._spool.remove(path)
            return ModelHookCloudSendOutcome(
                state=EnumHookCloudSendState.SENT,
                sent=len(batch),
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
                kept=len(batch) - done,
                status=503,
                detail=json.dumps(reply.body, sort_keys=True)[:400],
                sent_keys=tuple(keys[:done]),
            )
        index = reply.body.get("index")
        if reply.status == 422 and isinstance(index, int) and 0 <= index < len(batch):
            reason = str(reply.body.get("error", "refused"))
            self._spool.park(batch[index][0], f"door 422 {reason}")
            return self._kept(batch, 1, 422, reason, kept_less=1)
        if reply.status in (401, 403):
            self._token.invalidate()
        detail = json.dumps(reply.body, sort_keys=True)[:400]
        return self._kept(batch, 0, reply.status, detail)

    @staticmethod
    def _merged(
        outcomes: list[ModelHookCloudSendOutcome], parked: int
    ) -> ModelHookCloudSendOutcome:
        """One outcome for a cycle's posts: SENT when every post was, PARTIAL when some records left, else RETRY."""
        if len(outcomes) == 1:
            return outcomes[0].model_copy(
                update={"parked": outcomes[0].parked + parked}
            )
        sent = sum(o.sent for o in outcomes)
        refused = next(
            (o for o in outcomes if o.state is not EnumHookCloudSendState.SENT), None
        )
        if refused is None:
            state = EnumHookCloudSendState.SENT
        elif sent > 0:
            state = EnumHookCloudSendState.PARTIAL
        else:
            state = EnumHookCloudSendState.RETRY
        return ModelHookCloudSendOutcome(
            state=state,
            sent=sent,
            parked=parked + sum(o.parked for o in outcomes),
            kept=sum(o.kept for o in outcomes),
            status=202 if refused is None else refused.status,
            detail="" if refused is None else refused.detail,
            sent_keys=tuple(key for o in outcomes for key in o.sent_keys),
        )

    def _kept_all(
        self, count: int, parked: int, status: int | None, detail: str
    ) -> ModelHookCloudSendOutcome:
        return ModelHookCloudSendOutcome(
            state=EnumHookCloudSendState.RETRY,
            parked=parked,
            kept=count,
            status=status,
            detail=detail,
        )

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

    def _batches(
        self, topic: str, settings: ModelHookCloudCaptureOverlay
    ) -> tuple[list[tuple[list[tuple[Path, dict[str, str]]], list[str]]], int]:
        """The oldest records in up to ``concurrent_posts`` batches, each within the count and byte bounds.

        Unreadable or oversized records are parked. Records past the last batch's bounds wait for the next cycle."""
        groups: list[tuple[list[tuple[Path, dict[str, str]]], list[str]]] = []
        batch: list[tuple[Path, dict[str, str]]] = []
        keys: list[str] = []
        parked = 0
        size = _BATCH_OVERHEAD
        paths = self._spool.pending(settings.batch_size * settings.concurrent_posts)
        for path in paths:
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
            if batch and (
                len(batch) >= settings.batch_size
                or size + record_size > settings.max_batch_bytes
            ):
                groups.append((batch, keys))
                if len(groups) >= settings.concurrent_posts:
                    batch, keys = [], []
                    break
                batch, keys, size = [], [], _BATCH_OVERHEAD
            size += record_size
            batch.append((path, record))
            keys.append(key)
        if batch:
            groups.append((batch, keys))
        return groups, parked


__all__ = ["HandlerHookCloudSend", "hook_event_key", "wire_record"]
