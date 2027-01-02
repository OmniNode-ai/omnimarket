# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27000: the hook cloud sender deletes a spooled hook event only on the door's confirmation."""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import threading
import uuid
from collections.abc import Callable
from pathlib import Path

import pytest

from omnimarket.models.hook_cloud_send.model_hook_cloud_send import (
    EnumHookCloudSendState,
    ModelIngestReply,
)
from omnimarket.models.overlay_documents.model_hook_cloud_capture_overlay import (
    EnumHookCloudRoute,
    ModelHookCloudCaptureOverlay,
)
from omnimarket.nodes.node_gateway_batch_ingest_effect.event_identity import (
    derive_event_id,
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

pytestmark = pytest.mark.unit

TOPIC = "onex.evt.omniclaude.tool-executed.v1"
DOOR = "https://door.example/v1/gateway/batch-ingest"


def _direct(**overrides: object) -> ModelHookCloudCaptureOverlay:
    values: dict[str, object] = {
        "route": "direct",
        "endpoint": DOOR,
        "token_ref": "env:GATEWAY_INGEST_TOKEN",
        "topic": TOPIC,
    }
    values.update(overrides)
    return ModelHookCloudCaptureOverlay.model_validate(values)


class _Transport:
    def __init__(self, reply: Callable[[dict[str, object]], ModelIngestReply]) -> None:
        self.reply = reply
        self.bodies: list[dict[str, object]] = []
        self.tokens: list[str] = []

    def post(
        self, url: str, token: str, body: bytes, timeout_s: float
    ) -> ModelIngestReply:
        document = json.loads(body)
        self.bodies.append(document)
        self.tokens.append(token)
        return self.reply(document)


class _Token:
    def __init__(self) -> None:
        self.invalidated = 0

    def token(self, token_ref: str) -> str:
        return "dev-token"

    def invalidate(self) -> None:
        self.invalidated += 1


def _spool_events(directory: Path, count: int, content: str = "x") -> list[str]:
    directory.mkdir(parents=True, exist_ok=True)
    ids = []
    for i in range(count):
        hook_id = str(uuid.uuid4())
        record = {
            "correlation_id": "s-1",
            "event_id": str(uuid.uuid4()),
            "event_type": "hook.event",
            "payload": {"event_id": hook_id, "payload": {"tool_input": content}},
            "queued_at": "2026-12-07T02:00:00+00:00",
        }
        name = f"{1796600000000000000 + i:020d}_{record['event_id']}.json"
        (directory / name).write_text(json.dumps(record, sort_keys=True))
        ids.append(hook_id)
    return ids


def _handler(
    spool_dir: Path, reply: Callable[[dict[str, object]], ModelIngestReply]
) -> tuple[HandlerHookCloudSend, CloudSpool, _Transport, _Token]:
    spool = CloudSpool(spool_dir)
    transport, token = _Transport(reply), _Token()
    return (
        HandlerHookCloudSend(spool=spool, transport=transport, token=token),
        spool,
        transport,
        token,
    )


def _status(
    code: int, **body: object
) -> Callable[[dict[str, object]], ModelIngestReply]:
    return lambda _doc: ModelIngestReply(status=code, body=dict(body))


def test_a_202_removes_every_sent_record(tmp_path: Path) -> None:
    ids = _spool_events(tmp_path, 3)
    handler, spool, transport, _ = _handler(tmp_path, _status(202, published=3))
    outcome = handler.drain_once(_direct())
    assert outcome.state is EnumHookCloudSendState.SENT
    assert outcome.sent == 3
    assert list(outcome.sent_keys) == ids
    assert spool.depth() == 0
    assert transport.tokens == ["dev-token"]


@pytest.mark.parametrize("code", [500, 502, 503, 504])
def test_a_5xx_keeps_every_record(tmp_path: Path, code: int) -> None:
    _spool_events(tmp_path, 4)
    handler, spool, _, _ = _handler(tmp_path, _status(code, error="publish-failed"))
    outcome = handler.drain_once(_direct())
    assert outcome.state is EnumHookCloudSendState.RETRY
    assert outcome.kept == 4
    assert spool.depth() == 4


def test_no_answer_keeps_every_record(tmp_path: Path) -> None:
    _spool_events(tmp_path, 2)

    def unreachable(_doc: dict[str, object]) -> ModelIngestReply:
        raise ConnectionError("door unreachable")

    handler, spool, _, _ = _handler(tmp_path, unreachable)
    assert handler.drain_once(_direct()).state is EnumHookCloudSendState.RETRY
    assert spool.depth() == 2


def test_the_spool_survives_a_sender_crash(tmp_path: Path) -> None:
    ids = _spool_events(tmp_path, 3)

    def crash(_doc: dict[str, object]) -> ModelIngestReply:
        raise SystemExit("sender killed mid-send")

    handler, spool, _, _ = _handler(tmp_path, crash)
    with pytest.raises(SystemExit):
        handler.drain_once(_direct())
    assert spool.depth() == 3
    restarted, spool, _, _ = _handler(tmp_path, _status(202, published=3))
    outcome = restarted.drain_once(_direct())
    assert list(outcome.sent_keys) == ids
    assert spool.depth() == 0


def test_a_partial_503_removes_only_the_published_prefix(tmp_path: Path) -> None:
    ids = _spool_events(tmp_path, 4)
    handler, spool, _, _ = _handler(
        tmp_path, _status(503, error="publish-failed", published=2)
    )
    outcome = handler.drain_once(_direct())
    assert outcome.state is EnumHookCloudSendState.PARTIAL
    assert list(outcome.sent_keys) == ids[:2]
    assert spool.depth() == 2


def test_a_record_the_door_refuses_by_name_is_parked_on_disk(tmp_path: Path) -> None:
    _spool_events(tmp_path, 3)
    handler, spool, _, _ = _handler(
        tmp_path, _status(422, error="record-too-large", index=1)
    )
    outcome = handler.drain_once(_direct())
    assert outcome.state is EnumHookCloudSendState.RETRY
    assert outcome.parked == 1
    assert spool.depth() == 2
    parked = [
        p for p in spool.parked_dir.iterdir() if not p.name.endswith(".reason.json")
    ]
    assert len(parked) == 1


def test_a_refused_token_is_dropped_and_every_record_kept(tmp_path: Path) -> None:
    _spool_events(tmp_path, 1)
    handler, spool, _, token = _handler(tmp_path, _status(401, error="token-invalid"))
    assert handler.drain_once(_direct()).state is EnumHookCloudSendState.RETRY
    assert token.invalidated == 1
    assert spool.depth() == 1


def test_each_value_is_the_spooled_bytes_keyed_by_the_hook_event_id(
    tmp_path: Path,
) -> None:
    ids = _spool_events(
        tmp_path, 2, content="secret-looking AKIA0000 full payload " * 50
    )
    raw = [p.read_bytes() for p in CloudSpool(tmp_path).pending(10)]
    handler, _, transport, _ = _handler(tmp_path, _status(202, published=2))
    handler.drain_once(_direct())
    records = transport.bodies[0]["records"]
    assert isinstance(records, list)
    for record, body, hook_id in zip(records, raw, ids, strict=True):
        assert base64.b64decode(record["value"]) == body
        assert base64.b64decode(record["key"]).decode() == hook_id
        assert record["envelope_id"] == hook_id
        assert record["topic"] == TOPIC
        assert record["event_id"] == derive_event_id(TOPIC, hook_id.encode(), {}, body)


def test_batches_keep_to_the_count_and_byte_bounds(tmp_path: Path) -> None:
    _spool_events(tmp_path, 5, content="y" * 3000)
    handler, spool, transport, _ = _handler(tmp_path, _status(202))
    handler.drain_once(_direct(batch_size=2))
    handler.drain_once(_direct(max_batch_bytes=12_000))
    sizes = [
        len(body["records"])
        for body in transport.bodies
        if isinstance(body["records"], list)
    ]
    assert sizes == [2, 2]
    assert spool.depth() == 1


def test_a_record_over_the_batch_bound_is_parked_not_sent(tmp_path: Path) -> None:
    _spool_events(tmp_path, 1, content="z" * 20_000)
    handler, spool, transport, _ = _handler(tmp_path, _status(202))
    outcome = handler.drain_once(_direct(max_batch_bytes=8_192))
    assert outcome.parked == 1
    assert transport.bodies == []
    assert spool.depth() == 0


def test_the_route_keeps_the_accepting_marker(tmp_path: Path) -> None:
    _spool_events(tmp_path, 1)
    handler, spool, transport, _ = _handler(tmp_path, _status(202))
    handler.drain_once(_direct())
    assert (tmp_path / CLOUD_SPOOL_ACCEPTING).read_text().strip() == "direct"
    _spool_events(tmp_path, 1)
    off = handler.drain_once(ModelHookCloudCaptureOverlay(route=EnumHookCloudRoute.OFF))
    assert off.state is EnumHookCloudSendState.HELD
    assert not (tmp_path / CLOUD_SPOOL_ACCEPTING).exists()
    assert spool.depth() == 1
    assert len(transport.bodies) == 1


def test_via_lab_stops_taking_events_and_drains_what_direct_took(
    tmp_path: Path,
) -> None:
    """OMN-27000 phase 2: under via-lab the lab forwarder carries new events; the residue still goes out here."""
    handler, spool, transport, _ = _handler(tmp_path, _status(202))
    handler.drain_once(_direct())
    residue = _spool_events(tmp_path, 2)
    via_lab = handler.drain_once(_direct(route="via-lab"))
    assert not (tmp_path / CLOUD_SPOOL_ACCEPTING).exists()
    assert via_lab.state is EnumHookCloudSendState.SENT
    assert sorted(via_lab.sent_keys) == sorted(residue)
    assert spool.depth() == 0
    _spool_events(tmp_path, 1)
    no_door = handler.drain_once(
        ModelHookCloudCaptureOverlay(route=EnumHookCloudRoute.VIA_LAB)
    )
    assert no_door.state is EnumHookCloudSendState.HELD
    assert spool.depth() == 1
    assert len(transport.bodies) == 1


def test_route_direct_names_its_door() -> None:
    with pytest.raises(ValueError, match="route direct needs"):
        ModelHookCloudCaptureOverlay.model_validate({"route": "direct"})
    with pytest.raises(ValueError, match="token_ref"):
        _direct(token_ref="the-token-itself")


def test_settings_come_from_the_store_then_the_last_read_then_the_bootstrap() -> None:
    answers: list[dict[str, object] | Exception] = [
        {"route": "via-lab"},
        RuntimeError("bus down"),
    ]

    def store() -> dict[str, object] | None:
        answer = answers.pop(0) if answers else None
        if isinstance(answer, Exception):
            raise answer
        return answer

    source = HookCloudSettingsSource(store, lambda: {"route": "off"})
    assert source.read().route is EnumHookCloudRoute.VIA_LAB
    assert source.source == "store"
    assert source.read().route is EnumHookCloudRoute.VIA_LAB
    assert source.source == "last-read"
    fresh = HookCloudSettingsSource(lambda: None, lambda: None)
    assert fresh.read().route is EnumHookCloudRoute.OFF
    assert (
        HookCloudSettingsSource(lambda: None, lambda: {"route": "via-lab"}).read().route
        is EnumHookCloudRoute.VIA_LAB
    )


def test_a_slow_settings_read_does_not_spend_the_drain_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.nodes.node_hook_cloud_send_effect import (
        runtime_hook_cloud_send_tick as tick,
    )

    ids = _spool_events(tmp_path, 2)
    handler, spool, _, _ = _handler(tmp_path, _status(202))
    now = [0.0]
    monkeypatch.setattr(tick.time, "monotonic", lambda: now[0])

    def slow_store() -> dict[str, object]:
        now[0] += 500.0
        return _direct().model_dump(mode="json")

    source = HookCloudSettingsSource(slow_store, lambda: None)
    summary = tick.run_tick(tmp_path, 200.0, source=source, handler=handler)
    assert summary["sent"] == len(ids)
    assert spool.depth() == 0


def test_a_file_token_reference_cannot_leave_the_home(tmp_path: Path) -> None:
    from omnimarket.nodes.node_hook_cloud_send_effect.adapters.adapter_ingest_https import (
        IngestTokenUnavailableError,
        RefIngestToken,
    )

    home = tmp_path / "home"
    home.mkdir()
    outside = tmp_path / "outside.env"
    outside.write_text("DOOR_TOKEN=leaked\n", encoding="utf-8")
    outside.chmod(0o600)
    inside = home / "door.env"
    inside.write_text("DOOR_TOKEN=held\n", encoding="utf-8")
    inside.chmod(0o600)
    token = RefIngestToken(environ={}, home=home)
    assert token.token("file:door.env#DOOR_TOKEN") == "held"
    with pytest.raises(IngestTokenUnavailableError, match="under the home"):
        token.token(f"file:{outside}#DOOR_TOKEN")


def test_a_tick_past_its_hard_deadline_starts_no_cycle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.nodes.node_hook_cloud_send_effect import (
        runtime_hook_cloud_send_tick as tick,
    )

    _spool_events(tmp_path, 2)
    handler, spool, _, _ = _handler(tmp_path, _status(202))
    now = [1000.0]
    monkeypatch.setattr(tick.time, "monotonic", lambda: now[0])
    source = HookCloudSettingsSource(
        lambda: _direct().model_dump(mode="json"), lambda: None
    )
    summary = tick.run_tick(
        tmp_path, 200.0, hard_deadline=900.0, source=source, handler=handler
    )
    assert summary["cycles"] == 0
    assert spool.depth() == 2


_AWS_STDERR = {
    "expired sign-in": (
        "Error when retrieving token from sso: Token has expired and refresh failed"
    ),
    "denied read": (
        "An error occurred (AccessDeniedException) when calling the GetSecretValue "
        "operation: not authorized"
    ),
    "secret not found": (
        "An error occurred (ResourceNotFoundException) when calling the "
        "GetSecretValue operation: no such secret"
    ),
    "profile not found": "The config profile (nobody) could not be found",
    "no credentials": "Unable to locate credentials",
    "endpoint unreachable": "Could not connect to the endpoint URL",
    "unrecognised aws error": "something nobody has seen",
}


def _failing_aws(directory: Path, stderr: str) -> str:
    script = directory / "aws"
    script.write_text(
        "#!/bin/sh\n"
        "echo stdout-marker\n"
        f"cat >&2 <<'END'\n{stderr} stderr-marker\nEND\n"
        "exit 255\n",
        encoding="utf-8",
    )
    script.chmod(0o700)
    return str(script)


@pytest.mark.parametrize(("named", "stderr"), sorted(_AWS_STDERR.items()))
def test_token_error_class_is_named_and_no_output_is_printed(
    tmp_path: Path, named: str, stderr: str
) -> None:
    from omnimarket.nodes.node_hook_cloud_send_effect.adapters.adapter_ingest_https import (
        RefIngestToken,
    )

    spool_dir = tmp_path / "spool"
    _spool_events(spool_dir, 1)
    transport = _Transport(_status(202))
    handler = HandlerHookCloudSend(
        spool=CloudSpool(spool_dir),
        transport=transport,
        **{"token": RefIngestToken(aws_cli=_failing_aws(tmp_path, stderr))},
    )
    outcome = handler.drain_once(_direct(token_ref="aws-sm:dev:door/token#value"))
    assert outcome.state is EnumHookCloudSendState.RETRY
    assert outcome.detail == (
        f"no door token: aws secretsmanager exited 255 for door/token: {named}"
    )
    assert "marker" not in outcome.model_dump_json()
    assert transport.bodies == []


_KILLED_CHILD = """
import sys
import time

from omnimarket.nodes.node_hook_cloud_send_effect import (
    runtime_hook_cloud_send_tick as tick,
)

stage, state_dir = sys.argv[1], sys.argv[2]


def hang(*args, **kwargs):
    sys.stderr.write("stub-hung\\n")
    sys.stderr.flush()
    time.sleep(600)


def document():
    return {
        "route": "direct",
        "endpoint": "https://door.example/v1/gateway/batch-ingest",
        "token_ref": "env:GATEWAY_INGEST_TOKEN",
        "topic": "onex.evt.omniclaude.tool-executed.v1",
    }


tick.live_store_document = hang if stage == "settings read" else document
if stage == "token read":
    tick.RefIngestToken.token = hang
if stage == "post":
    tick.HttpsIngestTransport.post = hang
tick.main(["--state-dir", state_dir])
"""


@pytest.mark.parametrize(
    ("stage", "reached"),
    [
        ("settings read", ["settings read"]),
        ("token read", ["settings read", "token read"]),
        ("post", ["settings read", "token read", "post"]),
    ],
)
def test_a_killed_pass_logs_phase_it_reached(
    tmp_path: Path, stage: str, reached: list[str]
) -> None:
    spool_dir = tmp_path / "spool"
    _spool_events(spool_dir, 1)
    env = {
        **os.environ,
        "ONEX_HOOK_CLOUD_SPOOL_DIR": str(spool_dir),
        "GATEWAY_INGEST_TOKEN": "dev-token",
    }
    child = subprocess.Popen(
        [sys.executable, "-c", _KILLED_CHILD, stage, str(tmp_path / "state")],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
    )
    watchdog = threading.Timer(120, child.kill)
    watchdog.start()
    lines: list[str] = []
    try:
        assert child.stderr is not None
        for line in child.stderr:
            lines.append(line.rstrip("\n"))
            if lines[-1] == "stub-hung":
                break
    finally:
        watchdog.cancel()
        child.kill()
        child.wait()
    assert lines[-1:] == ["stub-hung"], lines
    logged = [line.split("phase: ", 1)[1] for line in lines if "phase: " in line]
    assert logged == reached
