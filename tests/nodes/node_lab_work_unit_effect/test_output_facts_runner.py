# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28657 -- what a host answers for a request that names a byte count, run
through the real runner on a local repository, and for one that does not."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env
from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory
from omnibase_infra.event_bus.models.config.model_kafka_event_bus_config import (
    ModelKafkaEventBusConfig,
)

from omnimarket.nodes.node_lab_work_unit_effect.handlers.handler_host_capacity_advertise_effect import (
    HandlerHostCapacityAdvertiseEffect,
)
from omnimarket.nodes.node_lab_work_unit_effect.handlers.handler_lab_work_unit_effect import (
    HandlerLabWorkUnitEffect,
)
from omnimarket.nodes.node_lab_work_unit_effect.models.model_lab_work_unit import (
    ModelLabWorkUnitReceipt,
    ModelLabWorkUnitRequest,
)
from omnimarket.nodes.node_lab_work_unit_effect.protocols import HostReading
from omnimarket.nodes.node_lab_work_unit_effect.protocols.local_shell_work_runner import (
    LocalShellLabWorkExecutor,
)

pytestmark = pytest.mark.unit

DEFAULT: int = ModelKafkaEventBusConfig.model_fields["max_request_size"].default
_OUTPUT_MODULE = (
    "omnimarket.nodes.node_lab_work_unit_effect.handlers.handler_lab_work_unit_effect"
)


def ceiling(size: int | None = DEFAULT) -> Any:
    from omnimarket.nodes.node_lab_work_unit_effect.models.model_lab_work_output import (
        ModelProducerCeiling,
    )

    return ModelProducerCeiling(max_request_size=size)


@pytest.fixture
def origin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, str]:
    for name in ("OMNI_HOME", "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        monkeypatch.delenv(name, raising=False)
    repo = tmp_path / "origin" / "OmniNode-ai" / "sample.git"
    repo.mkdir(parents=True)

    def git(*args: str) -> str:
        identity = ("-c", "user.name=t", "-c", "user.email=t@example.invalid")
        return subprocess.run(
            ["git", "-C", str(repo), *identity, *args],
            check=True,
            capture_output=True,
            text=True,
            env=scrub_git_location_env(os.environ),
        ).stdout.strip()

    git("init", "-q")
    git("commit", "-q", "--allow-empty", "-m", "one")
    return tmp_path, git("rev-parse", "HEAD")


def executor(root: Path, **kwargs: Any) -> LocalShellLabWorkExecutor:
    return LocalShellLabWorkExecutor(
        root / "work", f"file://{root / 'origin'}", **kwargs
    )


def unit(
    sha: str, script: str = "", asked: int | None = None, **changes: Any
) -> ModelLabWorkUnitRequest:
    fields: dict[str, Any] = {
        "work_unit_id": f"lw-{uuid.uuid4().hex[:16]}",
        "target_host": "h1",
        "repo": "OmniNode-ai/sample",
        "commit_sha": sha,
        "argv": [sys.executable, "-c", script or "pass"],
        "lane": "lane-x",
    }
    if asked is not None:
        fields["receipt_output_bytes"] = asked
    return ModelLabWorkUnitRequest.model_validate({**fields, **changes})


def writes(data: bytes) -> str:
    return f"import sys; sys.stdout.buffer.write({data!r})"


def repeats(piece: bytes, times: int) -> str:
    return f"import sys; sys.stdout.buffer.write({piece!r} * {times})"


def run(
    origin: tuple[Path, str],
    script: str,
    asked: int | None,
    size: int | None | str = DEFAULT,
    **changes: Any,
) -> ModelLabWorkUnitReceipt:
    root, sha = origin
    kwargs: dict[str, Any] = {}
    if not isinstance(size, str):
        kwargs["ceiling"] = ceiling(size)
    request = unit(sha, script, asked, **changes)
    return executor(root, **kwargs).run(request, "h1")


def counts(receipt: ModelLabWorkUnitReceipt) -> tuple[Any, ...]:
    facts = receipt.output_facts
    assert facts is not None, "no output_facts"
    return (
        str(facts.execution),
        facts.source_bytes,
        facts.sent_source_bytes,
        facts.omitted_source_bytes,
        facts.representation,
    )


def old_tail(data: bytes) -> str:
    """The message of before: the last 8,000 characters of the last 16,000 bytes."""
    return data[-16000:].decode("utf-8", errors="replace")[-8000:]


def test_the_answer_is_the_end_of_the_output_with_counts(
    origin: tuple[Path, str],
) -> None:
    got = run(origin, writes(b"front-middle-END"), 3)
    assert got.output_tail == "END", "cut at the end of the output"
    assert counts(got) == ("started", 16, 3, 13, "utf-8")


def test_malformed_bytes_stay_visible_beside_a_literal_escape(
    origin: tuple[Path, str],
) -> None:
    got = run(origin, writes(b"\\xff\xff"), 100)
    assert got.output_tail == "\\xff\\xff"
    assert counts(got) == ("started", 5, 5, 0, "utf-8+escaped")


def test_a_limit_smaller_than_a_character_sends_nothing(
    origin: tuple[Path, str],
) -> None:
    got = run(origin, writes("aé".encode()), 1)
    assert got.output_tail == ""
    assert counts(got) == ("started", 3, 0, 3, "utf-8")


def test_a_long_plain_log_comes_back_whole(origin: tuple[Path, str]) -> None:
    got = run(origin, repeats(b"a", 300_000), 10**9)
    assert len(got.output_tail) == 300_000
    assert counts(got) == ("started", 300_000, 300_000, 0, "utf-8")


@pytest.mark.parametrize("piece", [b"\x01", "é".encode()], ids=["control", "non_ascii"])
def test_output_too_large_once_serialized_falls_back(
    origin: tuple[Path, str], piece: bytes
) -> None:
    times = 200_000 // len(piece)
    got = run(origin, repeats(piece, times), 200_000)
    assert got.output_facts is None
    assert got.output_tail == old_tail(piece * times)


@pytest.mark.parametrize("size", ["unread", DEFAULT - 1])
@pytest.mark.parametrize("data", [b"", b"abc"])
def test_an_unread_or_lowered_ceiling_answers_as_before(
    origin: tuple[Path, str], size: int | str, data: bytes
) -> None:
    got = run(origin, writes(data), 100, size)
    assert got.output_facts is None
    assert got.output_tail == data.decode()


def test_an_empty_log_below_the_default_fits_its_record(
    origin: tuple[Path, str],
) -> None:
    got = run(origin, "pass", 100, 4096)
    assert got.output_facts is None
    envelope = ModelEventEnvelope[dict[str, object]](
        payload=got.model_dump(mode="json"), correlation_id=uuid.uuid4()
    )
    assert len(json.dumps(envelope.model_dump(mode="json")).encode()) < 4096


def test_without_the_field_the_message_is_the_one_of_before(
    origin: tuple[Path, str],
) -> None:
    piece = "é€x".encode()
    got = run(origin, repeats(piece, 4000), None)
    assert got.output_tail.encode() == old_tail(piece * 4000).encode()
    assert "output_facts" not in got.model_dump(mode="json")


@pytest.mark.parametrize("asked", [None, 100])
def test_a_launch_that_fails_carries_no_earlier_log(
    origin: tuple[Path, str], asked: int | None
) -> None:
    root, _ = origin
    request = unit("f" * 40, asked=asked)
    log = root / "work" / "logs" / f"{request.work_unit_id}.log"
    log.parent.mkdir(parents=True)
    log.write_text("an earlier run")
    got = executor(root, ceiling=ceiling()).run(request, "h1")
    if asked is None:
        assert got.output_tail == "an earlier run", "the message of before"
        return
    assert got.output_tail == ""
    assert got.log_path == ""
    assert counts(got)[0] == "not_started"


def test_a_process_that_cannot_be_started_is_not_started(
    origin: tuple[Path, str],
) -> None:
    root, sha = origin
    broken = root / "broken"
    broken.write_text("#!/no/such/interpreter\n")
    broken.chmod(0o755)
    request = unit(sha, asked=100, argv=[str(broken)])
    got = executor(root, ceiling=ceiling()).run(request, "h1")
    assert got.status == "infra_error", got.detail
    assert counts(got)[0] == "not_started"


def test_the_runners_own_timeout_is_started(origin: tuple[Path, str]) -> None:
    got = run(origin, "import time; time.sleep(30)", 100, timeout_seconds=1)
    assert got.status == "timed_out"
    assert counts(got)[0] == "started"


def test_two_jobs_at_once_keep_their_own_logs(origin: tuple[Path, str]) -> None:
    root, sha = origin
    runner = executor(root, ceiling=ceiling())
    requests = [unit(sha, writes(word), 100) for word in (b"first", b"second")]
    with ThreadPoolExecutor(max_workers=2) as pool:
        got = list(pool.map(lambda r: runner.run(r, "h1"), requests))
    assert [item.output_tail for item in got] == ["first", "second"]


# --- the output handler on its own: faults the runner cannot stage ---


def _built(**changes: Any) -> ModelLabWorkUnitReceipt:
    fields: dict[str, Any] = {
        "work_unit_id": "lw-0123456789abcdef",
        "target_host": "h1",
        "host": "h1",
        "repo": "OmniNode-ai/sample",
        "commit_sha": "a" * 40,
        "status": "completed",
    }
    return ModelLabWorkUnitReceipt.model_validate({**fields, **changes})


def _output(
    log: Path,
    asked: int | None,
    *,
    started: bool = True,
    code_draft: bool = False,
    built: ModelLabWorkUnitReceipt | None = None,
) -> ModelLabWorkUnitReceipt:
    from omnimarket.nodes.node_lab_work_unit_effect.models.model_lab_work_output import (
        ModelLabWorkReceiptOutputRequest,
    )

    return HandlerLabWorkUnitEffect.build_output(
        ModelLabWorkReceiptOutputRequest(
            receipt=built or _built(),
            log=log,
            started=started,
            requested_bytes=asked,
            code_draft=code_draft,
            ceiling=ceiling(),
        )
    )


def test_an_unreadable_log_is_not_reported_as_empty(tmp_path: Path) -> None:
    got = _output(tmp_path / "missing.log", 100)
    assert counts(got) == ("started", None, None, None, None)
    assert got.output_tail == ""


def test_a_code_draft_keeps_its_message(tmp_path: Path) -> None:
    log = tmp_path / "a.log"
    log.write_text("out")
    built = _built(diff="d", diff_truncated=True)
    got = _output(log, 100, code_draft=True, built=built)
    assert got.output_facts is None
    assert (got.diff, got.diff_truncated, got.output_tail) == ("d", True, "out")


@pytest.mark.parametrize("asked", [None, 100])
def test_a_log_that_grows_after_sizing_loads_no_more(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, asked: int | None
) -> None:
    log = tmp_path / "a.log"
    log.write_bytes(b"0123456789")
    real_stat = Path.stat

    def stale_stat(self: Path, **kwargs: Any) -> Any:
        found = real_stat(self, **kwargs)
        if self != log:
            return found
        return SimpleNamespace(st_size=4, st_mode=found.st_mode)

    monkeypatch.setattr(Path, "stat", stale_stat)
    if asked is None:
        monkeypatch.setattr(f"{_OUTPUT_MODULE}.MAX_TAIL_CHARS", 2)
    got = _output(log, asked)
    kept = "23" if asked is None else "0123"
    assert got.output_tail == kept, "only the window that was sized"


def test_a_log_that_shrinks_after_sizing_claims_no_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = tmp_path / "a.log"
    log.write_bytes(b"0123")
    monkeypatch.setattr(f"{_OUTPUT_MODULE}._size", lambda _path: 10)
    got = _output(log, 100)
    assert counts(got) == ("started", None, None, None, None)
    assert got.output_tail == ""


def test_a_large_request_never_loads_a_large_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = tmp_path / "a.log"
    with log.open("wb") as handle:
        handle.truncate(200 * 1024**2)
    asked_for: list[int] = []
    real_open = Path.open

    def counting_open(self: Path, *args: Any, **kwargs: Any) -> Any:
        handle = real_open(self, *args, **kwargs)
        if self == log:
            real_read = handle.read

            def read(size: int = -1) -> Any:
                asked_for.append(size)
                return real_read(size)

            handle.read = read
        return handle

    monkeypatch.setattr(Path, "open", counting_open)
    got = _output(log, 10**12)
    assert got.output_facts is None
    assert asked_for == [16000]


# --- refusals, the opened producer, and receipts no host sent ---


class _Bus:
    def __init__(self, size: int) -> None:
        self.config = SimpleNamespace(max_request_size=size)


def _serving(tmp_path: Path, bus: object) -> HandlerLabWorkUnitEffect:
    return HandlerLabWorkUnitEffect.serving(
        bus,
        "h1",
        tmp_path,
        allowed_owners=("OmniNode-ai",),
        allowed_executables=("uv",),
    )


@pytest.mark.parametrize(
    ("size", "with_facts"), [(DEFAULT, True), (DEFAULT - 1, False)]
)
def test_runner_and_refusal_use_the_opened_producers_ceiling(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    size: int,
    with_facts: bool,
) -> None:
    other = DEFAULT - 1 if with_facts else DEFAULT
    monkeypatch.setenv("KAFKA_MAX_REQUEST_SIZE", str(other))
    handler = _serving(tmp_path, _Bus(size))
    refused = asyncio.run(handler.handle(unit("a" * 40, asked=5, argv=["bash"])))
    assert (refused.output_facts is not None) is with_facts
    assert vars(handler._runner)["_ceiling"] == ceiling(size)


def test_the_in_memory_bus_has_no_ceiling_and_an_unknown_one_is_unread() -> None:
    memory = EventBusInmemory(environment="local", group="ceiling")
    assert HandlerLabWorkUnitEffect.producer_ceiling(memory) == ceiling(None)
    assert HandlerLabWorkUnitEffect.producer_ceiling(object()) is None


def test_a_refusal_carries_facts_only_when_asked() -> None:
    handler = HandlerLabWorkUnitEffect("h1", ceiling=ceiling())
    asked = asyncio.run(handler.handle(unit("a" * 40, asked=5, argv=["bash"])))
    assert asked.status == "refused"
    assert counts(asked) == ("not_started", None, None, None, None)
    plain = asyncio.run(handler.handle(unit("a" * 40, argv=["bash"])))
    assert plain.output_facts is None


def test_a_refusal_of_a_very_long_name_stays_a_refusal() -> None:
    handler = HandlerLabWorkUnitEffect("h1", ceiling=ceiling())
    got = asyncio.run(handler.handle(unit("a" * 40, asked=5, argv=["x" * 5000])))
    assert got.status == "refused"
    assert counts(got)[0] == "not_started"
    assert len(got.detail) == 2000
    assert got.detail.endswith("[shortened]")


class _Reader:
    def read(self, tools: list[str]) -> HostReading:
        return HostReading(
            cores=8, load1=1.0, mem_available_bytes=8 * 1024**3, tools=("git",)
        )


@pytest.mark.parametrize("asked", [None, 3])
def test_one_in_memory_job_end_to_end(
    origin: tuple[Path, str], asked: int | None
) -> None:
    from omnimarket.lab_work.bus import LabWorkCaller, LabWorkHost

    root, sha = origin

    async def scenario() -> ModelLabWorkUnitReceipt:
        bus = EventBusInmemory(environment="local", group="output-facts")
        await bus.start()
        found = HandlerLabWorkUnitEffect.producer_ceiling(bus)
        host = LabWorkHost(
            bus,
            HandlerLabWorkUnitEffect(
                "h1", executor(root, ceiling=found), ceiling=found
            ),
            HandlerHostCapacityAdvertiseEffect(_Reader()),
        )
        await host.start(advertise=False)
        caller = LabWorkCaller(bus, wait_slack_seconds=60)
        await caller.start()
        try:
            return await caller.dispatch(unit(sha, writes(b"abcdef"), asked))
        finally:
            await caller.stop()
            await host.stop()
            await bus.close()

    got = asyncio.run(scenario())
    if asked is None:
        assert got.output_facts is None
        assert got.output_tail == "abcdef"
    else:
        assert got.output_tail == "def"
        assert counts(got) == ("started", 6, 3, 3, "utf-8")


@pytest.mark.parametrize("asked", [None, 3])
def test_the_callers_own_timeout_stays_unknown(asked: int | None) -> None:
    from omnimarket.lab_work.bus import LabWorkCaller
    from omnimarket.nodes.node_gpu_power_caps_effect.handlers.sender_lab_work_bus import (
        SenderLabWorkBus,
    )

    async def caller_times_out() -> ModelLabWorkUnitReceipt:
        bus = EventBusInmemory(environment="local", group="nobody-serves")
        await bus.start()
        caller = LabWorkCaller(bus, wait_slack_seconds=0)
        await caller.start()
        try:
            request = unit("a" * 40, asked=asked, timeout_seconds=1)
            return await caller.dispatch(request)
        finally:
            await caller.stop()
            await bus.close()

    class _Never:
        async def __aenter__(self) -> None:
            await asyncio.sleep(30)

        async def __aexit__(self, *exc: object) -> None:
            return None

    sender = SenderLabWorkBus(
        "dev", os.getcwd(), lambda *_: _Never(), max_wait_seconds=0.05
    )
    for got in (
        asyncio.run(caller_times_out()),
        sender.send(unit("a" * 40, asked=asked)),
    ):
        assert got.status == "infra_error"
        if asked is None:
            assert got.output_facts is None
        else:
            assert counts(got)[0] == "unknown"
