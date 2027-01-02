# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One tick of the lab hook forwarder (OMN-27000 phase 2), run by the Kubernetes Deployment ``hook-forward``.

Reads the ``hook_cloud_forward`` settings and the developer machine's ``hook_cloud_capture`` route (each from
the store first, then the last read, then the bootstrap file), reads the lab broker's hook event topic from
the saved offsets, keeps the named hosts' events on disk, releases them to the outbox as the route says, and
drains the outbox to the cloud dev batch ingest door until it is empty or the tick's budget is spent, with
``concurrent_posts`` sender lanes posting side by side, each backing off while the door confirms nothing.
A record larger than one batch is posted alone first, and a record parked as too large is taken back once the
settings let it be sent. The outcome carries how long each phase took and the door's answer times. Every record stays on disk until the door confirms it, so a
tick that is killed loses nothing. Writes ``last-run.json`` to the state directory and ``.status.json`` to
the spool.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import threading
import time
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from omnimarket.models.hook_cloud_send.model_hook_cloud_machine import (
    ModelHookCloudReleaseRequest,
)
from omnimarket.models.hook_cloud_send.model_hook_cloud_send import (
    EnumHookCloudSendState,
    ModelHookCloudSendOutcome,
    ModelIngestReply,
    ProtocolIngestToken,
    ProtocolIngestTransport,
)
from omnimarket.models.model_hook_cloud_forward import (
    ModelHookCloudForwardOutcome,
    ProtocolHookSource,
)
from omnimarket.models.overlay_documents.model_hook_cloud_capture_overlay import (
    EnumHookCloudRoute,
    ModelHookCloudCaptureOverlay,
)
from omnimarket.models.overlay_documents.model_hook_cloud_forward_overlay import (
    HOOK_CLOUD_FORWARD_OVERLAY_ID,
    ModelHookCloudForwardOverlay,
)
from omnimarket.nodes.node_hook_cloud_forward_effect.adapters.adapter_forward_spool import (
    ClaimingSpool,
    ForwardSpool,
    OutboxClaims,
)
from omnimarket.nodes.node_hook_cloud_forward_effect.adapters.adapter_kafka_source import (
    HookSourceError,
    KafkaHookSource,
)
from omnimarket.nodes.node_hook_cloud_forward_effect.handlers.handler_hook_cloud_forward import (
    HandlerHookCloudForward,
    lab_event_key,
)
from omnimarket.nodes.node_hook_cloud_forward_effect.handlers.handler_hook_cloud_forward_release import (
    HandlerHookCloudForwardRelease,
)
from omnimarket.nodes.node_hook_cloud_send_effect.adapters.adapter_cloud_spool import (
    CloudSpool,
)
from omnimarket.nodes.node_hook_cloud_send_effect.adapters.adapter_ingest_https import (
    HttpsIngestTransport,
    RefIngestToken,
)
from omnimarket.nodes.node_hook_cloud_send_effect.adapters.adapter_settings_source import (
    HookCloudSettingsSource,
    SettingsSource,
    bootstrap_file_document,
    live_store_document,
)
from omnimarket.nodes.node_hook_cloud_send_effect.handlers.handler_hook_cloud_send import (
    HandlerHookCloudSend,
    wire_record,
)

DEFAULT_BUDGET_SECONDS = 150.0
SPOOL_DIRNAME = "hook_cloud_forward"
SPOOL_DIR_ENV = "ONEX_HOOK_CLOUD_FORWARD_SPOOL_DIR"
STATUS_FILENAME = ".status.json"


def default_spool_dir(environ: Mapping[str, str]) -> Path:
    """``ONEX_HOOK_CLOUD_FORWARD_SPOOL_DIR``, else ``<ONEX_STATE_DIR>/hook_cloud_forward``; an absolute path only.

    A host's machine identity file may spell ``ONEX_STATE_DIR`` with an unexpanded variable, which a systemd
    environment file passes through literally (measured on the dev runtime host: the spool landed under a
    directory named ``$OMNI_HOME`` inside the working directory), so a relative path is refused."""
    value = environ.get(SPOOL_DIR_ENV) or ""
    if value:
        path = Path(value)
    else:
        state_dir = environ.get("ONEX_STATE_DIR")
        if not state_dir:
            raise RuntimeError(
                f"neither {SPOOL_DIR_ENV} nor ONEX_STATE_DIR names the forward spool"
            )
        path = Path(state_dir) / SPOOL_DIRNAME
    if not path.is_absolute() or "$" in str(path):
        raise RuntimeError(f"the forward spool path {path} is not an absolute path")
    return path


def door_settings(
    forward: ModelHookCloudForwardOverlay,
) -> ModelHookCloudCaptureOverlay:
    """The sender handler's settings for the outbox: always direct, to the forwarder's door."""
    document = forward.model_dump(
        include={
            "endpoint",
            "token_ref",
            "topic",
            "batch_size",
            "max_batch_bytes",
            "request_timeout_seconds",
            "backoff_initial_seconds",
            "backoff_max_seconds",
        }
    )
    # The forwarder owns the number of posts in flight: a sender handler that can post several batches per
    # call is told to post one, or each lane would multiply it.
    if "concurrent_posts" in ModelHookCloudCaptureOverlay.model_fields:
        document["concurrent_posts"] = 1
    return ModelHookCloudCaptureOverlay.model_validate(
        {**document, "route": EnumHookCloudRoute.DIRECT}
    )


@dataclass
class _Tally:
    """What the sender lanes of one tick did."""

    sent: int = 0
    parked: int = 0
    sent_keys: list[str] = field(default_factory=list)
    state: EnumHookCloudSendState = EnumHookCloudSendState.IDLE
    status: int | None = None
    detail: str = ""
    lock: threading.Lock = field(default_factory=threading.Lock)

    def add(self, outcome: ModelHookCloudSendOutcome) -> None:
        with self.lock:
            self.sent += outcome.sent
            self.parked += outcome.parked
            self.sent_keys.extend(outcome.sent_keys)
            # A lane that found nothing left does not hide what another lane's post was answered.
            if outcome.state is not EnumHookCloudSendState.IDLE:
                self.state = outcome.state
                self.status, self.detail = outcome.status, outcome.detail


class _TimedTransport:
    """Times every post to the door."""

    def __init__(self, inner: ProtocolIngestTransport) -> None:
        self._inner = inner
        self._lock = threading.Lock()
        self.seconds: list[float] = []

    def post(
        self, url: str, token: str, body: bytes, timeout_s: float
    ) -> ModelIngestReply:
        started = time.monotonic()
        try:
            return self._inner.post(url, token, body, timeout_s)
        finally:
            with self._lock:
                self.seconds.append(time.monotonic() - started)


def single_batch_bytes(topic: str, raw: bytes) -> int:
    """The size of the door body that carries this record alone, as the sender counts it."""
    record = wire_record(topic, lab_event_key(raw), raw)
    return len(b'{"records":[]}') + len(json.dumps(record, sort_keys=True)) + 1


class _OneRecordSpool(CloudSpool):
    """The outbox seen as one record, for a record posted alone."""

    def __init__(self, directory: Path, record: Path) -> None:
        super().__init__(directory)
        self._record = record

    def pending(self, limit: int) -> list[Path]:
        return [self._record] if self._record.exists() else []


def _send_large(
    spool: ForwardSpool,
    door: ModelHookCloudCaptureOverlay,
    forward: ModelHookCloudForwardOverlay,
    topic: str,
    transport: ProtocolIngestTransport,
    token: ProtocolIngestToken,
    tally: _Tally,
    deadline: float,
) -> None:
    """Post each record larger than one batch alone, unchanged, in a body of at most ``max_record_bytes``."""
    batch_bytes, record_bytes = door.max_batch_bytes, forward.max_record_bytes
    if record_bytes is None or record_bytes <= batch_bytes:
        return
    alone = door.model_copy(update={"batch_size": 1, "max_batch_bytes": record_bytes})
    for path in spool.outbox.pending(limit=10**9):
        if time.monotonic() >= deadline:
            return
        try:
            # base64 grows a value by a third, so a file under half a batch cannot exceed one.
            if path.stat().st_size * 2 < batch_bytes:
                continue
            size = single_batch_bytes(topic, path.read_bytes())
        except (OSError, ValueError):
            continue
        if not batch_bytes < size <= record_bytes:
            continue
        outcome = HandlerHookCloudSend(
            spool=_OneRecordSpool(spool.outbox.directory, path),
            transport=transport,
            token=token,
            key_of=lab_event_key,
        ).drain_once(alone)
        tally.add(outcome)
        if outcome.status == 413:
            spool.outbox.park(path, f"door 413: {size} bytes on the wire")
            tally.add(
                ModelHookCloudSendOutcome(
                    state=EnumHookCloudSendState.RETRY, parked=1, status=413
                )
            )


def _send_lane(
    handler: HandlerHookCloudSend,
    view: ClaimingSpool,
    door: ModelHookCloudCaptureOverlay,
    tally: _Tally,
    deadline: float,
    sleep: Callable[[float], None],
) -> None:
    """Post batch after batch until the outbox holds nothing free or the budget is spent."""
    backoff = 0.0
    while time.monotonic() < deadline:
        try:
            outcome = handler.drain_once(door)
        finally:
            view.release()
        tally.add(outcome)
        if outcome.state in (
            EnumHookCloudSendState.SENT,
            EnumHookCloudSendState.PARTIAL,
        ):
            backoff = 0.0
            continue
        if outcome.state is not EnumHookCloudSendState.RETRY:
            break
        backoff = min(
            door.backoff_max_seconds, max(door.backoff_initial_seconds, backoff * 2)
        )
        if time.monotonic() + backoff >= deadline:
            break
        sleep(backoff)


def forward_settings_source() -> SettingsSource[ModelHookCloudForwardOverlay]:
    return SettingsSource(
        lambda: live_store_document(HOOK_CLOUD_FORWARD_OVERLAY_ID),
        lambda: bootstrap_file_document(overlay_id=HOOK_CLOUD_FORWARD_OVERLAY_ID),
        ModelHookCloudForwardOverlay,
        HOOK_CLOUD_FORWARD_OVERLAY_ID,
    )


def route_settings_source() -> HookCloudSettingsSource:
    return HookCloudSettingsSource(live_store_document, bootstrap_file_document)


def run_tick(
    spool_dir: Path,
    budget_s: float,
    *,
    forward_source: SettingsSource[ModelHookCloudForwardOverlay] | None = None,
    route_source: HookCloudSettingsSource | None = None,
    make_source: Callable[[ModelHookCloudForwardOverlay], ProtocolHookSource]
    | None = None,
    transport: ProtocolIngestTransport | None = None,
    token: ProtocolIngestToken | None = None,
    clock: Callable[[], float] = time.time,
    sleep: Callable[[float], None] = time.sleep,
) -> ModelHookCloudForwardOutcome:
    forward = (forward_source or forward_settings_source()).read()
    capture = (route_source or route_settings_source()).read()
    spool = ForwardSpool(spool_dir)
    missing = forward.missing()
    if missing:
        return ModelHookCloudForwardOutcome(
            route=capture.route.value,
            state="unconfigured",
            detail=f"hook_cloud_forward names no {', '.join(missing)}",
        )
    source_topic = forward.source_topic or ""
    grace, intake_limit = forward.grace_seconds, forward.max_intake_records
    door_topic = forward.topic
    # missing() named none of these, so each is set.
    assert grace is not None
    assert intake_limit is not None
    assert door_topic is not None
    phases: dict[str, float] = {}
    started = mark = time.monotonic()

    def lap(phase: str) -> None:
        nonlocal mark
        phases[phase] = round(time.monotonic() - mark, 3)
        mark = time.monotonic()

    forwarder = HandlerHookCloudForward(spool)
    source = (make_source or _kafka_source)(forward)
    now = clock()
    read = None
    try:
        read = source.read(
            source_topic,
            spool.read_offsets(source_topic),
            int((now - grace) * 1000),
            intake_limit,
        )
        source_detail = ""
    except HookSourceError as exc:
        source_detail = f"lab broker unread: {exc}"[:300]
    lap("broker_read")
    kept = unreadable = read_count = lag = 0
    if read is not None:
        kept, unreadable = forwarder.intake(read, source_topic, forward.source_hosts)
        read_count, lag = len(read.records), read.lag
    lap("intake")
    releaser = HandlerHookCloudForwardRelease()
    moved = releaser.handle(
        ModelHookCloudReleaseRequest(
            capture=capture, forward=forward, spool_dir=spool_dir, now=clock()
        )
    )
    lap("release")
    door = door_settings(forward)
    tally = _Tally()
    timed = _TimedTransport(transport or HttpsIngestTransport())
    requeued = 0
    if moved.sending:
        largest = max(door.max_batch_bytes, forward.max_record_bytes or 0)
        requeued = spool.requeue_parked(
            lambda raw: single_batch_bytes(door_topic, raw) <= largest
        )
        deadline = started + (forward.send_budget_seconds or budget_s)
        door_token = token or RefIngestToken()
        # Set before the lanes start: each handler call keeps this marker, and they must not all write it.
        spool.outbox.set_accepting(door.route.value)
        _send_large(
            spool, door, forward, door_topic, timed, door_token, tally, deadline
        )
        claims = OutboxClaims()
        views = [
            ClaimingSpool(spool.outbox.directory, claims)
            for _ in range(forward.concurrent_posts or 1)
        ]
        with ThreadPoolExecutor(max_workers=len(views)) as pool:
            lanes = [
                pool.submit(
                    _send_lane,
                    HandlerHookCloudSend(
                        spool=view,
                        transport=timed,
                        token=door_token,
                        key_of=lab_event_key,
                    ),
                    view,
                    door,
                    tally,
                    deadline,
                    sleep,
                )
                for view in views
            ]
        for lane in lanes:
            lane.result()
    lap("send")
    return ModelHookCloudForwardOutcome(
        route=capture.route.value,
        state=tally.state.value if moved.sending else "held",
        read=read_count,
        kept=kept,
        unreadable=unreadable,
        **moved.model_dump(),
        sent=tally.sent,
        parked=tally.parked,
        outbox=spool.outbox.depth(),
        lag=lag,
        status=tally.status,
        detail="; ".join(filter(None, (source_detail, tally.detail))),
        sent_keys=tuple(tally.sent_keys),
        requeued=requeued,
        posts=len(timed.seconds),
        post_seconds_total=round(sum(timed.seconds), 3),
        post_seconds_max=round(max(timed.seconds, default=0.0), 3),
        phase_seconds=phases,
    )


def _kafka_source(forward: ModelHookCloudForwardOverlay) -> ProtocolHookSource:
    if forward.source_bootstrap is None:
        raise HookSourceError("hook_cloud_forward names no source_bootstrap")
    return KafkaHookSource(
        bootstrap=forward.source_bootstrap,
        sasl_mechanism=forward.source_sasl_mechanism,
        username_env=forward.source_sasl_username_env,
        password_env=forward.source_sasl_password_env,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="runtime_hook_cloud_forward_tick")
    parser.add_argument("--omni-home", type=Path, default=None)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--budget-seconds", type=float, default=DEFAULT_BUDGET_SECONDS)
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        stream=sys.stderr,
    )
    spool_dir = default_spool_dir(os.environ)
    outcome = run_tick(spool_dir, args.budget_seconds)
    line = outcome.model_dump(mode="json")
    line["at"] = datetime.now(UTC).isoformat(timespec="seconds")
    text = json.dumps(line, sort_keys=True) + "\n"
    for target in (args.state_dir / "last-run.json", spool_dir / STATUS_FILENAME):
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
