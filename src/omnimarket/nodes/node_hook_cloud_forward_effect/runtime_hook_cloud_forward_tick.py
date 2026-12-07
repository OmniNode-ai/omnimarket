# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One tick of the lab hook forwarder (OMN-27000 phase 2), the registry unit ``hook-cloud-forward-systemd``.

Reads the ``hook_cloud_forward`` settings and the developer machine's ``hook_cloud_capture`` route (each from
the store first, then the last read, then the bootstrap file), reads the lab broker's hook event topic from
the saved offsets, keeps the named hosts' events on disk, releases them to the outbox as the route says, and
drains the outbox to the cloud dev batch ingest door until it is empty or the tick's budget is spent,
backing off while the door confirms nothing. Every record stays on disk until the door confirms it, so a
tick that is killed loses nothing. Writes ``last-run.json`` to the state directory and ``.status.json`` to
the spool.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path

from omnimarket.models.overlay_documents.model_hook_cloud_capture_overlay import (
    EnumHookCloudRoute,
    ModelHookCloudCaptureOverlay,
)
from omnimarket.models.overlay_documents.model_hook_cloud_forward_overlay import (
    HOOK_CLOUD_FORWARD_OVERLAY_ID,
    ModelHookCloudForwardOverlay,
)
from omnimarket.nodes.node_hook_cloud_forward_effect.adapters.adapter_forward_spool import (
    ForwardSpool,
)
from omnimarket.nodes.node_hook_cloud_forward_effect.adapters.adapter_kafka_source import (
    HookSourceError,
    KafkaHookSource,
)
from omnimarket.nodes.node_hook_cloud_forward_effect.handlers.handler_hook_cloud_forward import (
    HandlerHookCloudForward,
    lab_event_key,
)
from omnimarket.nodes.node_hook_cloud_forward_effect.models.model_hook_cloud_forward import (
    ModelHookCloudForwardOutcome,
    ProtocolHookSource,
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
)
from omnimarket.nodes.node_hook_cloud_send_effect.models.model_hook_cloud_send import (
    EnumHookCloudSendState,
    ProtocolIngestToken,
    ProtocolIngestTransport,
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
    return ModelHookCloudCaptureOverlay(
        route=EnumHookCloudRoute.DIRECT,
        endpoint=forward.endpoint,
        token_ref=forward.token_ref,
        topic=forward.topic,
        batch_size=forward.batch_size,
        max_batch_bytes=forward.max_batch_bytes,
        request_timeout_seconds=forward.request_timeout_seconds,
        backoff_initial_seconds=forward.backoff_initial_seconds,
        backoff_max_seconds=forward.backoff_max_seconds,
    )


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
    route = (route_source or route_settings_source()).read().route
    spool = ForwardSpool(spool_dir)
    missing = forward.missing()
    if missing:
        return ModelHookCloudForwardOutcome(
            route=route.value,
            state="unconfigured",
            detail=f"hook_cloud_forward names no {', '.join(missing)}",
        )
    source_topic = forward.source_topic or ""
    started = time.monotonic()
    forwarder = HandlerHookCloudForward(spool)
    source = (make_source or _kafka_source)(forward)
    now = clock()
    try:
        read = source.read(
            source_topic,
            spool.read_offsets(source_topic),
            int((now - forward.grace_seconds) * 1000),
            forward.max_intake_records,
        )
        kept, unreadable = forwarder.intake(read, source_topic, forward.source_hosts)
        read_count, lag, source_detail = len(read.records), read.lag, ""
    except HookSourceError as exc:
        kept = unreadable = read_count = lag = 0
        source_detail = f"lab broker unread: {exc}"[:300]
    released, pruned, held = forwarder.release(route, clock(), forward.grace_seconds)
    sender = HandlerHookCloudSend(
        spool=spool.outbox,
        transport=transport or HttpsIngestTransport(),
        token=token or RefIngestToken(),
        key_of=lab_event_key,
    )
    door = door_settings(forward)
    sent = parked = 0
    sent_keys: list[str] = []
    state, status, detail = EnumHookCloudSendState.IDLE, None, ""
    backoff = 0.0
    while route is not EnumHookCloudRoute.OFF and time.monotonic() - started < budget_s:
        outcome = sender.drain_once(door)
        sent += outcome.sent
        parked += outcome.parked
        sent_keys.extend(outcome.sent_keys)
        state, status, detail = outcome.state, outcome.status, outcome.detail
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
        if time.monotonic() - started + backoff >= budget_s:
            break
        sleep(backoff)
    return ModelHookCloudForwardOutcome(
        route=route.value,
        state=state.value if route is not EnumHookCloudRoute.OFF else "held",
        read=read_count,
        kept=kept,
        unreadable=unreadable,
        released=released,
        pruned=pruned,
        held=held,
        sent=sent,
        parked=parked,
        outbox=spool.outbox.depth(),
        lag=lag,
        status=status,
        detail="; ".join(d for d in (source_detail, detail) if d),
        sent_keys=tuple(sent_keys),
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
