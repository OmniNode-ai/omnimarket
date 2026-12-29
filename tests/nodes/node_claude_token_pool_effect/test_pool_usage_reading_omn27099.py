# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A login no lane has used is read, and the usage verdict command is published over the rows (OMN-27099).

The reading pass makes one small ``stream-json`` call under each label that holds no fresh reading,
stores what the stream reports on that label, and publishes the usage verdict compute's command over
the pool's rows. No real call is made here: the engine is a fixture script, and the publisher a list.

Every token here is fake, assembled at run time so no scanner reads one in the source.
"""

from __future__ import annotations

import functools
import json
import sys
import threading
import time
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import BaseModel, SecretStr

from omnimarket.models.delegation.model_claude_credential_probe import (
    ModelClaudeCredentialProbeReceipt,
    ModelClaudeCredentialProbeRequest,
    ModelClaudeUsageReport,
)
from omnimarket.nodes.node_claude_token_pool_effect import (
    runtime_claude_pool_tick as tick,
)
from omnimarket.nodes.node_claude_token_pool_effect import (
    runtime_claude_token_pool as cli,
)
from omnimarket.nodes.node_claude_token_pool_effect.handlers.adapter_limit_probe import (
    HeadlessLimitProbe,
    _run_module,
)
from omnimarket.nodes.node_claude_token_pool_effect.handlers.handler_claude_token_pool import (
    HandlerClaudeTokenPool,
)
from omnimarket.nodes.node_claude_token_pool_effect.handlers.handler_pool_usage_reading import (
    HandlerPoolLabelCall,
    HandlerPoolUsageReading,
    HandlerPoolUsageReadingOperation,
)
from omnimarket.nodes.node_claude_token_pool_effect.models.model_claude_pool_usage_reading import (
    ModelPoolUsageReadingOperationRequest,
    ModelPoolUsageReadingRequest,
    ModelPoolUsageReadingResult,
)
from omnimarket.nodes.node_claude_token_pool_effect.models.model_claude_token_pool import (
    ModelClaudeTokenPoolRequest,
)
from omnimarket.nodes.node_claude_token_pool_effect.models.model_claude_token_rotation import (
    ModelLimitProbeSettings,
    ModelRotationOverlay,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_claude_credential_probe import (
    HandlerClaudeCredentialProbe,
    load_claude_credential_probe_policy,
    usage_reports,
)
from omnimarket.nodes.node_pool_usage_verdict_compute.handlers.handler_pool_usage_verdict import (
    HandlerPoolUsageVerdict,
)
from omnimarket.nodes.node_pool_usage_verdict_compute.models import (
    ModelPoolUsagePolicy,
    ModelPoolUsageRequest,
    ModelPoolUsageWindowPolicy,
)

pytestmark = pytest.mark.unit

T0 = datetime(2026, 12, 29, 12, 0, tzinfo=UTC)
RESET = T0 + timedelta(days=3)
WINDOW = ModelPoolUsageWindowPolicy(drain_at=0.8, limited_at=0.98)
POLICY = ModelPoolUsagePolicy(
    five_hour=WINDOW, weekly=WINDOW, max_reading_age_seconds=900
)
SETTINGS = ModelLimitProbeSettings(
    model="fixture-model",
    prompt="Reply with the single word ok",
    timeout_seconds=30,
    limited_patterns=("hit your weekly limit",),
    reset_pattern=r"resets (?P<month>[A-Za-z]{3}) (?P<day>\d{1,2}), (?P<hour>\d{1,2})",
    reset_margin_seconds=0,
)


def fake_token(seed: str) -> str:
    return "sk-ant-" + "oat01-" + (seed * 64)[:96]


def usage_line(share: float, reset: datetime = RESET) -> str:
    """One report in the shape a stream carries: the share sits under its window."""
    return json.dumps(
        {
            "type": "rate_limit_event",
            "rate_limit_info": {
                "status": "allowed",
                "resetsAt": int(reset.timestamp()),
                "rateLimitType": "seven_day",
                "unifiedWindows": {
                    "seven_day": {
                        "utilization": share,
                        "resetsAt": int(reset.timestamp()),
                    }
                },
            },
        }
    )


class Clock:
    def __init__(self) -> None:
        self.at = T0

    def __call__(self) -> datetime:
        return self.at


class Reader:
    """Stands for the call: answers the reports a label's stream would carry."""

    def __init__(self, shares: dict[str, float] | None = None) -> None:
        self.shares = shares or {}
        self.asked: list[str] = []

    def read_usage(
        self, labels: Sequence[str]
    ) -> dict[str, tuple[ModelClaudeUsageReport, ...]]:
        self.asked.extend(labels)
        return {label: self._reports(label) for label in labels}

    def _reports(self, label: str) -> tuple[ModelClaudeUsageReport, ...]:
        if label not in self.shares:
            return ()
        return (
            ModelClaudeUsageReport(
                window="seven_day",
                utilization=self.shares[label],
                resets_at=RESET.timestamp(),
            ),
        )


class Publisher:
    def __init__(self, error: Exception | None = None) -> None:
        self.sent: list[tuple[str, str]] = []
        self.error = error

    def publish(self, topic: str, event: BaseModel) -> None:
        if self.error is not None:
            raise self.error
        self.sent.append((topic, event.model_dump_json()))


Rig = tuple[HandlerClaudeTokenPool, Clock, Path]


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    from omnimarket.inference.local_byok_credential_adapter import (
        LocalByokCredentialStore,
    )

    clock = Clock()
    pool = HandlerClaudeTokenPool(
        store=LocalByokCredentialStore(db_path=tmp_path / "store" / "evidence.sqlite"),
        status_path=tmp_path / "cache" / "claude-token-pool.json",
        host="host-a",
        now=clock,
    )
    for label, seed in (("lane-label", "a"), ("idle-label", "b")):
        pool.handle(
            ModelClaudeTokenPoolRequest(
                operation="add",
                label=label,
                setup_token_output=SecretStr(fake_token(seed)),
            )
        )
    return pool, clock, tmp_path


def record(pool: HandlerClaudeTokenPool, label: str, share: float) -> None:
    pool.handle(
        ModelClaudeTokenPoolRequest(
            operation="record_usage",
            label=label,
            window="seven_day",
            utilization=share,
            resets_at=RESET,
        )
    )


def readings(pool: HandlerClaudeTokenPool) -> dict[str, float | None]:
    status = pool.handle(ModelClaudeTokenPoolRequest(operation="status"))
    return {r.label: r.seven_day_utilization for r in status.readings}


def run_pass(
    pool: HandlerClaudeTokenPool,
    clock: Clock,
    reader: Reader,
    publisher: Publisher | None,
) -> ModelPoolUsageReadingResult:
    return HandlerPoolUsageReading(
        pool=pool, reader=reader, publisher=publisher, now=clock
    ).handle(
        ModelPoolUsageReadingRequest(
            policy=POLICY, command_topic=cli.verdict_command_topic()
        )
    )


def test_a_label_no_lane_used_holds_a_reading_after_the_pass(rig: Rig) -> None:
    pool, clock, _ = rig
    assert readings(pool) == {"lane-label": None, "idle-label": None}

    result = run_pass(
        pool, clock, Reader({"lane-label": 0.1, "idle-label": 0.91}), Publisher()
    )

    assert readings(pool) == {"lane-label": 0.1, "idle-label": 0.91}
    assert result.labels_read == ("lane-label", "idle-label")
    assert result.labels_unread == ()


def test_the_verdict_command_is_published_over_the_rows_the_pass_left(
    rig: Rig,
) -> None:
    pool, clock, _ = rig
    record(pool, "lane-label", 0.1)
    publisher = Publisher()

    result = run_pass(pool, clock, Reader({"idle-label": 0.91}), publisher)

    ((topic, body),) = publisher.sent
    assert topic == cli.verdict_command_topic()
    assert topic == "onex.cmd.omnimarket.pool-usage-verdict-requested.v1"
    command = ModelPoolUsageRequest.model_validate_json(body)
    assert command.policy == POLICY
    assert command.correlation_id == result.correlation_id
    assert result.command_state == "published"
    verdicts = HandlerPoolUsageVerdict().handle(command)
    assert {u.label: u.verdict for u in verdicts.labels} == {
        "lane-label": "ok",
        "idle-label": "drain",
    }


def test_only_a_label_without_a_fresh_reading_is_read(rig: Rig) -> None:
    pool, clock, _ = rig
    record(pool, "lane-label", 0.1)
    reader = Reader({"lane-label": 0.2, "idle-label": 0.3})
    # as old as the verdict still trusts: not read again
    clock.at = T0 + timedelta(seconds=POLICY.max_reading_age_seconds)
    run_pass(pool, clock, reader, Publisher())
    assert reader.asked == ["idle-label"]

    # one second older than the verdict trusts: read again
    reader.asked.clear()
    clock.at = T0 + timedelta(seconds=POLICY.max_reading_age_seconds + 1)
    run_pass(pool, clock, reader, Publisher())
    assert reader.asked == ["lane-label"]
    assert readings(pool)["lane-label"] == 0.2


def test_a_revoked_label_is_not_called(rig: Rig) -> None:
    pool, clock, _ = rig
    pool.handle(
        ModelClaudeTokenPoolRequest(operation="mark_revoked", label="idle-label")
    )
    reader = Reader({"lane-label": 0.1, "idle-label": 0.3})

    run_pass(pool, clock, reader, Publisher())

    assert reader.asked == ["lane-label"]


def test_a_call_that_reports_nothing_leaves_the_label_unread_and_named(
    rig: Rig,
) -> None:
    pool, clock, _ = rig
    publisher = Publisher()

    result = run_pass(pool, clock, Reader({"lane-label": 0.1}), publisher)

    assert result.labels_read == ("lane-label",)
    assert result.labels_unread == ("idle-label",)
    assert readings(pool)["idle-label"] is None
    # the command still carries every row, the unread one included
    command = ModelPoolUsageRequest.model_validate_json(publisher.sent[0][1])
    assert [r.label for r in command.readings] == ["lane-label", "idle-label"]


def test_a_pool_with_nothing_to_read_still_publishes(rig: Rig) -> None:
    pool, clock, _ = rig
    record(pool, "lane-label", 0.1)
    record(pool, "idle-label", 0.2)
    reader, publisher = Reader(), Publisher()

    result = run_pass(pool, clock, reader, publisher)

    assert reader.asked == []
    assert result.command_state == "published"
    assert len(publisher.sent) == 1


def test_a_refused_publication_is_named_and_the_reading_stays(rig: Rig) -> None:
    pool, clock, _ = rig

    result = run_pass(
        pool,
        clock,
        Reader({"idle-label": 0.3}),
        Publisher(error=ConnectionError("broker away")),
    )

    assert result.command_state == "publish_failed:ConnectionError"
    assert readings(pool)["idle-label"] == 0.3


def test_without_a_bus_the_readings_are_stored_and_the_command_is_not_sent(
    rig: Rig,
) -> None:
    pool, clock, _ = rig

    result = run_pass(pool, clock, Reader({"idle-label": 0.3}), None)

    assert result.command_state == "no_bus"
    assert readings(pool)["idle-label"] == 0.3


def test_a_stream_report_is_read_from_its_window_with_the_top_level_behind() -> None:
    other = json.dumps({"type": "assistant", "message": {}})
    top_only = json.dumps(
        {
            "type": "rate_limit_event",
            "rate_limit_info": {
                "rateLimitType": "five_hour",
                "utilization": 0.25,
                "resetsAt": 1800000000,
            },
        }
    )
    stream = "\n".join(
        ["not json", "[1]", other, usage_line(0.5), usage_line(0.68), top_only]
    )

    got = {r.window: r for r in usage_reports(stream)}

    # the last report of a window wins
    assert got["seven_day"].utilization == 0.68
    assert got["seven_day"].resets_at == RESET.timestamp()
    assert got["five_hour"].utilization == 0.25
    assert got["five_hour"].resets_at == 1800000000


@pytest.mark.parametrize(
    ("share", "expected"),
    [(1.02, 1.0), (-0.1, 0.0), (True, None), ("0.5", None), (None, None)],
)
def test_a_share_is_a_fraction_or_nothing(share: object, expected: object) -> None:
    line = json.dumps(
        {
            "type": "rate_limit_event",
            "rate_limit_info": {
                "unifiedWindows": {"seven_day": {"utilization": share}}
            },
        }
    )

    (report,) = usage_reports(line)

    assert report.utilization == expected
    assert report.resets_at is None


def test_a_window_the_pool_does_not_keep_is_left_out() -> None:
    line = json.dumps(
        {
            "type": "rate_limit_event",
            "rate_limit_info": {"rateLimitType": "overage", "utilization": 0.5},
        }
    )

    assert usage_reports(line) == ()


def _engine(tmp_path: Path) -> Path:
    """A fixture ``claude``: answers a stream only when asked for one, and reports the share."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    path = bin_dir / "claude"
    path.write_text(
        f"#!{sys.executable}\n"
        "import os, sys\n"
        "args = sys.argv[1:]\n"
        "assert args[args.index('--output-format') + 1] == 'stream-json'\n"
        "assert '--verbose' in args and '-p' in args\n"
        "assert os.environ['CLAUDE_CODE_OAUTH_TOKEN'].startswith('sk-ant-')\n"
        f"print({usage_line(0.42)!r})\n"
    )
    path.chmod(0o700)
    return bin_dir


def label_call(secret: object, run: object = None) -> HandlerPoolLabelCall:
    return HandlerPoolLabelCall(
        secret=secret,
        probe_with=lambda draw, ask: HeadlessLimitProbe(
            secret=draw,
            settings=SETTINGS,
            lane_overlay_yaml=cli.lane_overlay_yaml,
            run=ask,
        ),
        run=run or functools.partial(_run_module, timeout=90),
    )


def test_the_call_is_a_stream_json_call_under_the_labels_own_login(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", f"{_engine(tmp_path)}:/usr/bin:/bin")
    seen: list[str] = []

    def secret(label: str) -> SecretStr:
        seen.append(label)
        return SecretStr(fake_token("b"))

    (report,) = label_call(secret).read_usage(["idle-label"])["idle-label"]

    assert seen == ["idle-label"]
    assert (report.window, report.utilization) == ("seven_day", 0.42)


def test_a_label_without_a_stored_token_is_not_called() -> None:
    def never(*_: object) -> tuple[int, str]:
        raise AssertionError("no call is made without a token")

    assert label_call(lambda _: None, never).read_usage(["idle-label"]) == {
        "idle-label": ()
    }


@pytest.mark.parametrize("out", ["", "not a receipt", "{}"])
def test_a_call_that_prints_no_receipt_reads_nothing(out: str) -> None:
    call = label_call(lambda _: SecretStr(fake_token("b")), lambda *_: (1, out))

    assert call.read_usage(["idle-label"]) == {"idle-label": ()}


def test_a_token_the_store_refuses_leaves_only_that_label_unread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", f"{_engine(tmp_path)}:/usr/bin:/bin")

    def secret(label: str) -> SecretStr:
        if label == "refused":
            raise RuntimeError("the store refused")
        return SecretStr(fake_token("b"))

    got = label_call(secret).read_usage(["refused", "idle-label"])

    assert got["refused"] == ()
    assert [r.utilization for r in got["idle-label"]] == [0.42]


def test_tokens_are_drawn_one_at_a_time_and_the_calls_run_side_by_side() -> None:
    drawing: list[str] = []
    most: list[int] = []
    both = threading.Barrier(2, timeout=10)

    def secret(label: str) -> SecretStr:
        drawing.append(label)
        most.append(len(drawing))
        time.sleep(0.05)
        drawing.remove(label)
        return SecretStr(fake_token("b"))

    def run(*_: object) -> tuple[int, str]:
        both.wait()  # breaks, and the labels read nothing, when the calls run one by one
        printed = ModelClaudeCredentialProbeReceipt(
            wall_seconds=0,
            model="fixture-model",
            exit_cause="answered",
            usage=(ModelClaudeUsageReport(window="seven_day", utilization=0.5),),
        )
        return 0, printed.model_dump_json()

    got = label_call(secret, run).read_usage(["a", "b"])

    assert max(most) == 1
    assert [len(got[x]) for x in ("a", "b")] == [1, 1]


def test_the_probe_reads_usage_only_when_asked(tmp_path: Path) -> None:
    policy = load_claude_credential_probe_policy()
    assert "stream-json" in policy.usage_argv
    assert "--verbose" in policy.usage_argv
    binary = tmp_path / "engine"
    binary.write_text(f"#!{sys.executable}\nprint({usage_line(0.42)!r})\n")
    binary.chmod(0o700)
    handler = HandlerClaudeCredentialProbe(
        policy.model_copy(update={"executable": str(binary)})
    )
    request = ModelClaudeCredentialProbeRequest(
        prompt="ok", model="fixture-model", timeout_seconds=30
    )

    assert handler.handle(request).usage == ()
    read = handler.handle(request.model_copy(update={"read_usage": True}))
    assert [r.utilization for r in read.usage] == [0.42]


def _overlay(source_host: str, *, probe: bool = True) -> ModelRotationOverlay:
    body: dict[str, object] = {
        "hosts": [
            {
                "name": name,
                "scheduler": "systemd-user",
                "venv": "v",
                "token_file": "t",
            }
            for name in ("host-a", "host-b")
        ],
        "marks_source": {
            "host": source_host,
            "ssh_target": source_host,
            "mirror_path": "m",
            "max_age_seconds": 900,
        },
        "events_file": "e.jsonl",
        "unit_environment": {},
        "schedule": {"interval_seconds": 300},
    }
    if probe:
        body["limit_recheck"] = {
            "policy": {"interval_seconds": 1800},
            "probe": SETTINGS.model_dump(),
        }
    return ModelRotationOverlay.model_validate(body)


@pytest.mark.parametrize(
    ("source", "probe"), [("host-b", True), ("host-a", False)], ids=["other", "off"]
)
def test_only_the_marks_source_with_a_probe_declared_reads(
    rig: Rig, source: str, probe: bool
) -> None:
    pool, _, _ = rig

    result = cli.run_usage_reading(
        "host-a", registry_root="r", overlay=_overlay(source, probe=probe), pool=pool
    )

    assert result.command_state == "not_configured"
    assert result.labels_read == ()


def test_a_host_the_overlay_does_not_declare_is_refused(rig: Rig) -> None:
    pool, _, _ = rig

    with pytest.raises(ValueError, match="not a host"):
        cli.run_usage_reading(
            "host-z", registry_root="r", overlay=_overlay("host-a"), pool=pool
        )


def test_a_deployed_source_host_reads_with_the_declared_probe_and_verdict_policy(
    rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pool, _, _ = rig
    root = tmp_path / "roots"
    (root / "node_pool_usage_verdict_compute").mkdir(parents=True)
    (root / "node_pool_usage_verdict_compute" / "overlay.yaml").write_text(
        json.dumps(POLICY.model_dump())
    )
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(root))
    monkeypatch.setenv("PATH", f"{_engine(tmp_path)}:/usr/bin:/bin")

    result = cli.run_usage_reading(
        "host-a", registry_root=str(tmp_path), overlay=_overlay("host-a"), pool=pool
    )

    assert result.labels_read == ("lane-label", "idle-label")
    # the overlay declares no bus: the readings are stored and no command is sent
    assert result.command_state == "no_bus"
    assert readings(pool) == {"lane-label": 0.42, "idle-label": 0.42}


def test_a_kafka_overlay_publishes_on_its_lane_under_the_registry_root(
    rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pool, _, _ = rig
    record(pool, "lane-label", 0.1)
    record(pool, "idle-label", 0.2)
    built: list[dict[str, object]] = []
    sent: list[str] = []

    class Bus:
        def __init__(self, **kwargs: object) -> None:
            built.append(kwargs)

        def publish(self, topic: str, _event: BaseModel) -> None:
            sent.append(topic)

    monkeypatch.setattr(cli, "BusLaneEventPublisher", Bus)
    monkeypatch.setattr(cli, "load_structured_overlay", lambda *_: POLICY)
    overlay = _overlay("host-a").model_dump()
    overlay["event_bus"] = {"type": "kafka", "lane": "dev"}

    result = cli.run_usage_reading(
        "host-a",
        registry_root=str(tmp_path),
        overlay=ModelRotationOverlay.model_validate(overlay),
        pool=pool,
    )

    assert result.command_state == "published"
    assert sent == [cli.verdict_command_topic()]
    assert built == [
        {
            "bus_lane": "dev",
            "workspace_root": str(tmp_path),
            "bootstrap_servers": None,
        }
    ]


@pytest.mark.parametrize(
    ("state", "read", "unread"),
    [("published", ("a",), ("b",)), ("not_configured", (), ())],
)
def test_the_tick_line_says_what_the_reading_pass_did(
    monkeypatch: pytest.MonkeyPatch,
    state: str,
    read: tuple[str, ...],
    unread: tuple[str, ...],
) -> None:
    asked: list[tuple[str, str]] = []

    def answer(host: str, *, registry_root: str) -> ModelPoolUsageReadingResult:
        asked.append((host, registry_root))
        return ModelPoolUsageReadingResult(
            labels_read=read, labels_unread=unread, command_state=state
        )

    monkeypatch.setattr(cli, "run_usage_reading", answer)

    assert cli.usage_fields("host-a", "r", False) == {
        "usage_reading": state,
        "usage_labels_read": list(read),
        "usage_labels_unread": list(unread),
    }
    assert asked == [("host-a", "r")]


def test_a_dry_run_tick_reads_nothing_and_a_failed_pass_is_named(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(_host: str, *, registry_root: str) -> None:
        raise ValueError("overlay refused")

    monkeypatch.setattr(cli, "run_usage_reading", refuse)

    assert cli.usage_fields("host-a", "r", True) == {"usage_reading": "dry_run"}
    assert cli.usage_fields("host-a", "r", False) == {
        "usage_reading": "failed:ValueError"
    }


def test_the_routed_operation_runs_the_same_pass_as_the_tick(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[tuple[str, str]] = []

    def answer(host: str, *, registry_root: str) -> ModelPoolUsageReadingResult:
        asked.append((host, registry_root))
        return ModelPoolUsageReadingResult(command_state="not_configured")

    monkeypatch.setattr(cli, "run_usage_reading", answer)

    result = HandlerPoolUsageReadingOperation().handle(
        ModelPoolUsageReadingOperationRequest(host="host-a", registry_root="r")
    )

    assert result.command_state == "not_configured"
    assert asked == [("host-a", "r")]


def test_the_deployed_tick_runs_the_reading_after_the_rotation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.nodes.node_claude_token_pool_effect.models.model_claude_token_rotation import (
        ModelClaudeTokenRotationResult,
        ModelRotationMarksSync,
    )

    order: list[str] = []

    def rotate(_host: str, **_: object) -> ModelClaudeTokenRotationResult:
        order.append("rotate")
        return ModelClaudeTokenRotationResult(
            outcome="kept",
            in_use_state="usable",
            host="host-a",
            rank=0,
            marks_sync=ModelRotationMarksSync(state="is_source"),
        )

    def read(_host: str, *, registry_root: str) -> ModelPoolUsageReadingResult:
        order.append(f"read {registry_root}")
        return ModelPoolUsageReadingResult(command_state="published")

    def no_labels(_host: str) -> None:
        raise ValueError("no labels in this test")

    monkeypatch.setattr(tick, "run_tick", rotate)
    monkeypatch.setattr(tick, "publish_labels", no_labels)
    monkeypatch.setattr(cli, "run_usage_reading", read)

    argv = ["--host", "host-a", "--omni-home", str(tmp_path)]
    assert tick.main([*argv, "--state-dir", str(tmp_path / "state")]) == 0

    assert order == ["rotate", f"read {tmp_path}"]
    (beat,) = (tmp_path / "state").rglob("last-run.json")
    assert "published" in beat.read_text(encoding="utf-8")
