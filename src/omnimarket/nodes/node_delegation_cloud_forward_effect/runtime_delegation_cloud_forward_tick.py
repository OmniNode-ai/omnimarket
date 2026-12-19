# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One tick of the delegation cloud forwarder (OMN-27910), the registry unit ``delegation-cloud-forward-systemd``.

Reads the ``delegation_cloud_forward`` settings (the store first, then the last read, then the bootstrap file),
reads each of the runtime's delegation terminal topics from the offsets it keeps on disk, keeps the named tenant's
terminals in that topic's outbox, and drains every outbox to the cloud batch ingest door until each is empty or
the tick's budget is spent, backing off while the door confirms nothing. Every record stays on disk until the door
confirms it, so a tick that is killed loses nothing. Writes ``last-run.json`` to the state directory and
``.status.json`` to the spool.

The broker reader, the spool, the door sender, the token reference and the settings source are the hook cloud
forwarder's own (node_hook_cloud_forward_effect, node_hook_cloud_send_effect); this tick only names which topics,
which tenant, and that each record's door topic is its source topic.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from omnimarket.models.hook_cloud_send.model_hook_cloud_send import (
    EnumHookCloudSendState,
    ProtocolIngestToken,
    ProtocolIngestTransport,
)
from omnimarket.models.overlay_documents.model_delegation_cloud_forward_overlay import (
    DELEGATION_CLOUD_FORWARD_OVERLAY_ID,
    ModelDelegationCloudForwardOverlay,
)
from omnimarket.models.overlay_documents.model_hook_cloud_capture_overlay import (
    EnumHookCloudRoute,
    ModelHookCloudCaptureOverlay,
)
from omnimarket.nodes.node_delegation_cloud_forward_effect.handlers.handler_delegation_cloud_forward import (
    HandlerDelegationCloudForward,
    terminal_key,
    topic_spool,
)
from omnimarket.nodes.node_delegation_cloud_forward_effect.models.model_delegation_cloud_forward import (
    ModelDelegationCloudForwardOutcome,
)
from omnimarket.nodes.node_hook_cloud_forward_effect.adapters.adapter_kafka_source import (
    HookSourceError,
    KafkaHookSource,
)
from omnimarket.nodes.node_hook_cloud_forward_effect.models.model_hook_cloud_forward import (
    ProtocolHookSource,
)
from omnimarket.nodes.node_hook_cloud_send_effect.adapters.adapter_ingest_https import (
    HttpsIngestTransport,
    RefIngestToken,
)
from omnimarket.nodes.node_hook_cloud_send_effect.adapters.adapter_settings_source import (
    SettingsSource,
    bootstrap_file_document,
    live_store_document,
)
from omnimarket.nodes.node_hook_cloud_send_effect.handlers.handler_hook_cloud_send import (
    HandlerHookCloudSend,
)

DEFAULT_BUDGET_SECONDS = 150.0
SPOOL_DIRNAME = "spool"
STATUS_FILENAME = ".status.json"


def spool_dir_of(state_dir: Path) -> Path:
    """The forward spool, under the unit's own state directory; an absolute path only."""
    path = state_dir / SPOOL_DIRNAME
    if not path.is_absolute() or "$" in str(path):
        raise RuntimeError(f"the forward spool path {path} is not an absolute path")
    return path


def door_settings(
    forward: ModelDelegationCloudForwardOverlay, topic: str
) -> ModelHookCloudCaptureOverlay:
    """The sender handler's settings for one topic's outbox: always direct, to the door, under that topic."""
    return ModelHookCloudCaptureOverlay(
        route=EnumHookCloudRoute.DIRECT,
        endpoint=forward.endpoint,
        token_ref=forward.token_ref,
        topic=topic,
        batch_size=forward.batch_size,
        max_batch_bytes=forward.max_batch_bytes,
        request_timeout_seconds=forward.request_timeout_seconds,
        backoff_initial_seconds=forward.backoff_initial_seconds,
        backoff_max_seconds=forward.backoff_max_seconds,
    )


def forward_settings_source() -> SettingsSource[ModelDelegationCloudForwardOverlay]:
    return SettingsSource(
        lambda: live_store_document(DELEGATION_CLOUD_FORWARD_OVERLAY_ID),
        lambda: bootstrap_file_document(overlay_id=DELEGATION_CLOUD_FORWARD_OVERLAY_ID),
        ModelDelegationCloudForwardOverlay,
        DELEGATION_CLOUD_FORWARD_OVERLAY_ID,
    )


def run_tick(
    spool_dir: Path,
    budget_s: float,
    *,
    forward_source: SettingsSource[ModelDelegationCloudForwardOverlay] | None = None,
    make_source: Callable[[ModelDelegationCloudForwardOverlay], ProtocolHookSource]
    | None = None,
    transport: ProtocolIngestTransport | None = None,
    token: ProtocolIngestToken | None = None,
    clock: Callable[[], float] = time.time,
    sleep: Callable[[float], None] = time.sleep,
) -> ModelDelegationCloudForwardOutcome:
    forward = (forward_source or forward_settings_source()).read()
    missing = forward.missing()
    if missing or forward.tenant_id is None:
        return ModelDelegationCloudForwardOutcome(
            state="unconfigured",
            detail=f"delegation_cloud_forward names no {', '.join(missing)}",
        )
    started = time.monotonic()
    forwarder = HandlerDelegationCloudForward()
    source = (make_source or _kafka_source)(forward)
    start_ms = int((clock() - forward.start_lookback_seconds) * 1000)
    read_count = kept = other = unattributed = unreadable = lag = 0
    details: list[str] = []
    for topic in forward.source_topics:
        try:
            read = source.read(
                topic,
                topic_spool(spool_dir, topic).read_offsets(topic),
                start_ms,
                forward.max_intake_records,
            )
        except HookSourceError as exc:
            details.append(f"{topic} unread: {exc}"[:300])
            continue
        intake = forwarder.intake(spool_dir, read, topic, forward.tenant_id)
        read_count += len(read.records)
        lag += read.lag
        kept += intake.kept
        other += intake.other_tenant
        unattributed += intake.unattributed
        unreadable += intake.unreadable
    sender_transport = transport or HttpsIngestTransport()
    sender_token = token or RefIngestToken()
    sent = parked = 0
    sent_keys: list[str] = []
    state, status = EnumHookCloudSendState.IDLE, None
    for topic in forward.source_topics:
        sender = HandlerHookCloudSend(
            spool=topic_spool(spool_dir, topic).outbox,
            transport=sender_transport,
            token=sender_token,
            key_of=terminal_key,
        )
        door = door_settings(forward, topic)
        backoff = 0.0
        while time.monotonic() - started < budget_s:
            outcome = sender.drain_once(door)
            sent += outcome.sent
            parked += outcome.parked
            sent_keys.extend(outcome.sent_keys)
            if outcome.state is not EnumHookCloudSendState.IDLE:
                state, status = outcome.state, outcome.status
            if outcome.detail:
                details.append(f"{topic}: {outcome.detail}"[:400])
            if outcome.state in (
                EnumHookCloudSendState.SENT,
                EnumHookCloudSendState.PARTIAL,
            ):
                backoff = 0.0
                continue
            if outcome.state is not EnumHookCloudSendState.RETRY:
                break
            backoff = min(
                door.backoff_max_seconds,
                max(door.backoff_initial_seconds, backoff * 2),
            )
            if time.monotonic() - started + backoff >= budget_s:
                break
            sleep(backoff)
    outbox = sum(
        topic_spool(spool_dir, t).outbox.depth() for t in forward.source_topics
    )
    return ModelDelegationCloudForwardOutcome(
        state=state.value,
        read=read_count,
        kept=kept,
        other_tenant=other,
        unattributed=unattributed,
        unreadable=unreadable,
        sent=sent,
        parked=parked,
        outbox=outbox,
        lag=lag,
        status=status,
        detail="; ".join(details)[:1000],
        sent_keys=tuple(sent_keys),
    )


def _kafka_source(forward: ModelDelegationCloudForwardOverlay) -> ProtocolHookSource:
    if forward.source_bootstrap is None:
        raise HookSourceError("delegation_cloud_forward names no source_bootstrap")
    return KafkaHookSource(
        bootstrap=forward.source_bootstrap,
        sasl_mechanism=forward.source_sasl_mechanism,
        username_env=forward.source_sasl_username_env,
        password_env=forward.source_sasl_password_env,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="runtime_delegation_cloud_forward_tick")
    parser.add_argument("--omni-home", type=Path, default=None)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--budget-seconds", type=float, default=DEFAULT_BUDGET_SECONDS)
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        stream=sys.stderr,
    )
    spool_dir = spool_dir_of(args.state_dir.resolve())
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
