# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A stored usage refusal keeps the plan's models out until the stated reset (OMN-24676 AC6).

The harness road runs as deployed: the process runner launches a stand-in program,
the observation is folded by the projection handler into ``provider_quota_state``,
and each later request reads it back through the store reader with a new handler.
"""

from __future__ import annotations

import json
import sqlite3
import sys
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
import yaml
from pydantic import SecretStr

from omnimarket.enums.enum_harness_rung_refusal import EnumHarnessRungRefusal
from omnimarket.events.emit_effect_topic_publisher import EmitEffectTopicPublisher
from omnimarket.events.provider_quota import (
    EnumProviderQuotaSource,
    ModelProviderQuotaObserved,
)
from omnimarket.inference import provider_quota_state
from omnimarket.inference.provider_quota_state import (
    ModelProviderQuotaSnapshot,
    SqliteProviderQuotaReader,
    read_provider_quota_snapshot,
)
from omnimarket.models.delegation.model_delegation_routing_overlay import (
    ModelDelegationRoutingOverlay,
)
from omnimarket.models.model_harness_backend_call import ModelHarnessBackendCallResult
from omnimarket.nodes.node_delegate_skill_orchestrator.ports import (
    evidence_db_resolution,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_local_delegation_dispatch import (
    LocalDelegationDispatchPort,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_runtime_delegation_dispatch import (
    RuntimeDelegationDispatchPort,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_selection import (
    select_delegation_dispatch_port,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_harness_backend_call import (
    HandlerHarnessBackendCall,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_harness_delegation import (
    HandlerHarnessDelegation,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_harness_process_runner import (
    HandlerHarnessProcessRunner,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_harness_quota import (
    HandlerHarnessQuota,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_local_quota_record import (
    HandlerLocalQuotaRecord,
)
from omnimarket.nodes.node_projection_provider_quota.handlers import (
    HandlerProjectionProviderQuota,
)
from omnimarket.nodes.node_projection_provider_quota.models import (
    ModelProviderQuotaProjectionRequest,
)
from omnimarket.projection.sqlite_database import SqliteDatabaseAdapter
from tests.unit.delegation.harness_support_omn26219 import (
    GLM_ORIGIN,
    OVERLAY_FIXTURE,
    AcceptAllGate,
    ListCostSink,
    TierSettings,
    call_request,
    load_overlay,
    tier_row,
)
from tests.unit.delegation.test_harness_execute_producer_omn26220 import (
    LoopbackBus,
    accepted,
)

pytestmark = pytest.mark.unit

_IDS = tuple(backend.backend_id for backend in load_overlay().harness_backends)
_MODELS = {b.backend_id: str(b.model_name) for b in load_overlay().harness_backends}
_FLASH = next(i for i in _IDS if i.endswith("glm-flash"))
_GLM = next(i for i in _IDS if i.endswith("-glm"))
_OTHER = next(i for i in _IDS if i.endswith("sonnet"))
_RUNNER = (
    "omnimarket.nodes.node_llm_delegation_call_effect.handlers"
    ".handler_harness_process_runner"
)
_AGENTS = {
    "claude-glm": {
        "env": {"ANTHROPIC_BASE_URL": f"{GLM_ORIGIN}/api/anthropic"},
        "secret_env": {"ANTHROPIC_AUTH_TOKEN": "fixture.glm"},
    }
}
_REFUSAL = "[1308][Usage limit reached for 5 hour. Your limit will reset at {stamp}]"

# The stand-in harness logs each launch by model and answers from a file the test writes.
_STAND_IN = """#!{python}
import json, pathlib, sys
here = pathlib.Path(__file__).parent
model = sys.argv[sys.argv.index("--model") + 1]
with (here / "launches.log").open("a") as log:
    log.write(model + "\\n")
sys.stdin.read()
spec = json.loads((here / "answers.json").read_text())
print(json.dumps(spec["glm" if model.startswith("glm") else "other"]))
"""


def _overlay() -> ModelDelegationRoutingOverlay:
    """The fixture overlay with the other-credential rung in the ordinary order."""
    raw = yaml.safe_load(OVERLAY_FIXTURE.read_text())
    for backend in raw["harness_backends"]:
        if backend["backend_id"] == _OTHER:
            backend["explicit_pin_only"] = False
    return ModelDelegationRoutingOverlay.model_validate(raw)


class _Store:
    """``provider_quota_state`` filled by the projection fold, in a private file."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def emit(self, observation: ModelProviderQuotaObserved) -> None:
        folded = HandlerProjectionProviderQuota().handle(
            ModelProviderQuotaProjectionRequest.model_validate(
                observation.model_dump(mode="json")
            )
        )
        with sqlite3.connect(self.path) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS provider_quota_state (tenant_id, "
                "credential_ref, provider_id, model_scope, disposition, blocked_until, "
                "blocked_indefinitely, last_provider_code, block_reason, "
                "window_seconds, window_started_at, window_calls)"
            )
            for row in folded.rows:
                if not row.sets_block:
                    continue
                db.execute(
                    "INSERT INTO provider_quota_state VALUES "
                    "(?, ?, ?, ?, ?, ?, ?, ?, ?, 60, NULL, 0)",
                    (
                        str(row.tenant_id),
                        row.credential_ref,
                        row.provider_id,
                        row.model_scope,
                        row.disposition,
                        row.blocked_until.isoformat() if row.blocked_until else None,
                        int(row.blocked_indefinitely),
                        row.provider_code,
                        row.block_reason,
                    ),
                )

    def blocked_until(self) -> list[datetime]:
        if not self.path.exists():
            return []
        with sqlite3.connect(self.path) as db:
            rows = db.execute(
                "SELECT blocked_until FROM provider_quota_state"
            ).fetchall()
        return [datetime.fromisoformat(value) for (value,) in rows]


class _Lane:
    def __init__(self, tmp_path: Path) -> None:
        self.dir = tmp_path
        self.store = _Store(tmp_path / "quota.sqlite")
        program = tmp_path / "claude"
        program.write_text(_STAND_IN.format(python=sys.executable))
        program.chmod(0o700)
        self.answer_with_refusal(datetime.now(UTC) + timedelta(minutes=30))

    def environment(self) -> dict[str, str]:
        return {"PATH": str(self.dir), "HOME": str(self.dir)}

    def answer(self, glm: str, *, is_error: bool) -> None:
        record = {"type": "result", "result": glm, "is_error": is_error}
        (self.dir / "answers.json").write_text(
            json.dumps(
                {
                    "glm": record,
                    "other": {
                        "type": "result",
                        "is_error": False,
                        "result": "def add(a, b):\n    return a + b",
                    },
                }
            )
        )

    def answer_with_refusal(self, reset: datetime) -> str:
        """Refuse GLM, stating ``reset`` as the provider does: Beijing wall clock."""
        stamp = reset.astimezone(ZoneInfo("Asia/Shanghai")).strftime(
            "%Y-%m-%d %H:%M:%S"
        )
        self.answer(_REFUSAL.format(stamp=stamp), is_error=True)
        return stamp

    def launches(self) -> list[str]:
        log = self.dir / "launches.log"
        return log.read_text().split() if log.exists() else []

    async def request(
        self,
        *,
        pin: str | None = None,
        snapshot: Callable[[], ModelProviderQuotaSnapshot] | None = None,
    ) -> ModelHarnessBackendCallResult:
        """One request with a handler that has seen nothing before."""
        reader = SqliteProviderQuotaReader(self.store.path)
        handler = HandlerHarnessBackendCall(
            runner=HandlerHarnessProcessRunner(
                environment=self,
                agents=_AGENTS,
                settings=TierSettings({_OTHER: tier_row(["subscription"])}),
            ),
            gate=AcceptAllGate(),
            cost_sink=ListCostSink(),
            overlay=_overlay(),
            quota=HandlerHarnessQuota(
                agents=_AGENTS,
                snapshot=snapshot
                or (lambda: read_provider_quota_snapshot(reader, tenant_id=None)),
                sink=self.store,
                source=EnumProviderQuotaSource.INPROCESS_EFFECT,
            ),
        )
        with patch(
            f"{_RUNNER}.resolve_api_key_async",
            AsyncMock(return_value=SecretStr("stand-in")),
        ):
            return await handler.handle(call_request(pinned_backend_id=pin))


def _refused(result: ModelHarnessBackendCallResult) -> dict[str, tuple[str, ...]]:
    return {r.backend_id: r.refusals for r in result.refused_rungs}


async def test_stored_reset_is_the_stated_beijing_time(tmp_path: Path) -> None:
    lane = _Lane(tmp_path)
    reset = (datetime.now(UTC) + timedelta(minutes=30)).replace(microsecond=0)
    lane.answer_with_refusal(reset)

    await lane.request(pin=_FLASH)

    assert lane.store.blocked_until() == [reset]


async def test_next_request_launches_no_plan_model_and_another_credential_answers(
    tmp_path: Path,
) -> None:
    lane = _Lane(tmp_path)
    await lane.request(pin=_FLASH)
    before = lane.launches()

    result = await lane.request()

    assert lane.launches()[len(before) :] == [_MODELS[_OTHER]]
    assert result.status == "completed"
    assert result.backend_id == _OTHER
    assert [a.attempt for a in result.attempts] == [1]
    for backend_id in (_FLASH, _GLM):
        assert _refused(result)[backend_id] == (EnumHarnessRungRefusal.PROVIDER_QUOTA,)


async def test_the_plan_model_is_chosen_again_after_the_reset(tmp_path: Path) -> None:
    lane = _Lane(tmp_path)
    reset = (datetime.now(UTC) + timedelta(minutes=30)).replace(microsecond=0)
    lane.answer_with_refusal(reset)
    await lane.request(pin=_FLASH)
    lane.answer("def add(a, b):\n    return a + b", is_error=False)
    reader = SqliteProviderQuotaReader(lane.store.path)

    result = await lane.request(
        snapshot=lambda: read_provider_quota_snapshot(
            reader, tenant_id=None, now=reset + timedelta(seconds=1)
        )
    )

    assert result.status == "completed"
    assert result.backend_id == _FLASH
    assert _FLASH not in _refused(result)


async def test_pinned_request_on_a_refused_model_uses_no_attempt(
    tmp_path: Path,
) -> None:
    lane = _Lane(tmp_path)
    await lane.request(pin=_FLASH)
    before = lane.launches()

    result = await lane.request(pin=_GLM)

    assert result.status == "refused"
    assert result.attempts == ()
    assert _refused(result) == {_GLM: (EnumHarnessRungRefusal.PROVIDER_QUOTA,)}
    assert lane.launches() == before


async def test_a_store_that_does_not_answer_is_not_read_as_no_limit(
    tmp_path: Path,
) -> None:
    lane = _Lane(tmp_path)
    lane.store.path.write_bytes(b"this is not a database")

    result = await lane.request(pin=_FLASH)

    assert result.status == "refused"
    assert _refused(result) == {_FLASH: (EnumHarnessRungRefusal.QUOTA_UNREADABLE,)}
    assert lane.launches() == []


async def test_a_normal_answer_quoting_the_refusal_blocks_nothing(
    tmp_path: Path,
) -> None:
    lane = _Lane(tmp_path)
    quoted = _REFUSAL.format(stamp="2099-01-01 00:00:00")
    lane.answer(f"# the log line was: {quoted}\nx = 1", is_error=False)
    await lane.request(pin=_FLASH)
    lane.answer(quoted, is_error=False)
    await lane.request(pin=_FLASH)

    result = await lane.request(pin=_FLASH)

    assert lane.store.blocked_until() == []
    assert result.status != "refused"
    assert lane.launches() == [_MODELS[_FLASH]] * 3


# The text the command-line program prints for the provider's refusal (request id invented).
_RENDERED = (
    "API Error: Request rejected (429) \u00b7 [1308][Usage limit reached for 5 hour. "
    "Your limit will reset at {stamp}][20990101000000aaaaaaaaaaaaaaaa]"
)


def _stated(reset: datetime) -> str:
    return reset.astimezone(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d %H:%M:%S")


def _soon() -> datetime:
    return (datetime.now(UTC) + timedelta(minutes=30)).replace(microsecond=0)


def _call_of(
    lane: _Lane,
    handler: HandlerHarnessDelegation,
    quota: HandlerHarnessQuota | None = None,
) -> HandlerHarnessBackendCall:
    """The backend call with the reader and sink the handler under test was built with."""
    return HandlerHarnessBackendCall(
        runner=HandlerHarnessProcessRunner(
            environment=lane,
            agents=_AGENTS,
            settings=TierSettings({_OTHER: tier_row(["subscription"])}),
        ),
        gate=AcceptAllGate(),
        cost_sink=ListCostSink(),
        overlay=_overlay(),
        quota=quota
        or HandlerHarnessQuota(
            agents=_AGENTS,
            snapshot=handler._quota_snapshot,
            sink=handler._quota_sink(),
            source=EnumProviderQuotaSource.INPROCESS_EFFECT,
        ),
    )


@pytest.fixture
def stand_in_key() -> Iterator[None]:
    with patch(
        f"{_RUNNER}.resolve_api_key_async",
        AsyncMock(return_value=SecretStr("stand-in")),
    ):
        yield


@pytest.fixture
def published(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, object]]:
    """What the emit effect is asked to publish; nothing reaches a broker."""
    monkeypatch.delenv("ONEX_DATABASE_TOPOLOGY_PROFILE", raising=False)
    sent: list[dict[str, object]] = []

    def publish(_self: object, **kwargs: object) -> None:
        sent.append(kwargs)

    monkeypatch.setattr(EmitEffectTopicPublisher, "publish", publish)
    return sent


async def test_the_refusal_the_provider_really_sends_is_stored(tmp_path: Path) -> None:
    lane = _Lane(tmp_path)
    reset = _soon()
    lane.answer(_RENDERED.format(stamp=_stated(reset)), is_error=True)

    await lane.request(pin=_FLASH)
    second = await lane.request(pin=_GLM)

    assert lane.store.blocked_until() == [reset]
    assert lane.launches() == [_MODELS[_FLASH]]
    assert _refused(second) == {_GLM: (EnumHarnessRungRefusal.PROVIDER_QUOTA,)}


@pytest.mark.parametrize(
    "text",
    [
        "The log said: " + _RENDERED.format(stamp="2099-01-01 00:00:00"),
        _RENDERED.format(stamp="2099-01-01 00:00:00") + " was the line",
        "API Error: Request rejected (429) \u00b7 [1308][Usage limit reached for 5 hour.]",
        "API Error: Request rejected (429) \u00b7 Usage limit reached",
        _RENDERED.format(stamp="2099-01-01 00:00:00").replace("[1308]", "[1310]"),
    ],
    ids=["prose-before", "prose-after", "no-reset", "no-code-no-reset", "other-code"],
)
async def test_a_429_without_the_whole_refusal_form_stores_no_time(
    tmp_path: Path, text: str
) -> None:
    lane = _Lane(tmp_path)
    lane.answer(text, is_error=True)

    result = await lane.request(pin=_FLASH)

    assert lane.store.blocked_until() == []
    assert result.attempts[0].exit_cause == "not_logged_in"


async def test_the_printed_refusal_needs_no_request_id(tmp_path: Path) -> None:
    lane = _Lane(tmp_path)
    reset = _soon()
    printed = _RENDERED.format(stamp=_stated(reset))
    lane.answer(printed[: printed.rindex("[")], is_error=True)

    await lane.request(pin=_FLASH)

    assert lane.store.blocked_until() == [reset]


async def test_the_self_run_client_starts_one_plan_model_in_three_requests(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    published: list[dict[str, object]],
    stand_in_key: None,
) -> None:
    lane = _Lane(tmp_path)
    reset = _soon()
    lane.answer(_RENDERED.format(stamp=_stated(reset)), is_error=True)
    store = SqliteDatabaseAdapter(tmp_path / "delegation.sqlite")
    monkeypatch.setattr(
        evidence_db_resolution,
        "resolve_local_delegation_evidence_db",
        lambda: store,
    )
    results = []
    for pin in (_FLASH, _FLASH, _GLM):
        port = select_delegation_dispatch_port(LoopbackBus(accepted))
        assert isinstance(port, RuntimeDelegationDispatchPort)
        handler = port._local_harness
        assert isinstance(handler, HandlerHarnessDelegation)
        handler._call = _call_of(lane, handler)
        results.append(await handler.handle(call_request(pinned_backend_id=pin)))

    assert lane.launches() == [_MODELS[_FLASH]]
    assert [r.status for r in results[1:]] == ["refused", "refused"]
    assert _refused(results[1]) == {_FLASH: (EnumHarnessRungRefusal.PROVIDER_QUOTA,)}
    reader = SqliteProviderQuotaReader(store.db_path)
    snapshot = read_provider_quota_snapshot(reader, tenant_id=None)
    assert [b.blocked_until for b in snapshot.blocks] == [reset]
    assert [e["event_type"] for e in published].count("provider.quota.observed") == 1


async def test_the_in_process_road_records_and_reads_its_own_refusal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    published: list[dict[str, object]],
    stand_in_key: None,
) -> None:
    lane = _Lane(tmp_path)
    lane.answer(_RENDERED.format(stamp=_stated(_soon())), is_error=True)
    built: list[HandlerHarnessDelegation] = []

    def bind(handler: HandlerHarnessDelegation) -> HandlerHarnessBackendCall:
        built.append(handler)
        return _call_of(lane, handler)

    monkeypatch.setattr(HandlerHarnessDelegation, "_bind", bind)
    results = []
    for _ in range(2):
        port = LocalDelegationDispatchPort(
            evidence_db_path=tmp_path / "delegation.sqlite",
            harness_overlay=_overlay(),
        )
        results.append(await _dispatch(port, _FLASH))

    assert lane.launches() == [_MODELS[_FLASH]]
    assert "provider_quota" in str(results[1])
    assert "quota_unreadable" not in str(results)
    assert [e["event_type"] for e in published].count("provider.quota.observed") == 1


async def _dispatch(port: LocalDelegationDispatchPort, pin: str) -> dict[str, object]:
    return await port.dispatch(
        prompt="Write add(a, b).",
        task_type="code_generation",
        correlation_id=uuid4(),
        max_tokens=None,
        source_file_path=None,
        source_session_id=None,
        wait=True,
        execution_timeout_seconds=30,
        terminal_delivery_margin_seconds=5,
        quality_contract_mode="extend",
        acceptance_criteria=(),
        tenant_id="omninode",
        backend_id=pin,
    )


async def test_the_deployed_runtime_reads_the_stored_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stand_in_key: None
) -> None:
    lane = _Lane(tmp_path)
    await lane.request(pin=_FLASH)
    monkeypatch.setattr(
        provider_quota_state,
        "resolve_provider_quota_reader",
        lambda: SqliteProviderQuotaReader(lane.store.path),
    )
    handler = HandlerHarnessDelegation()

    result = await _call_of(lane, handler).handle(call_request(pinned_backend_id=_GLM))

    assert _refused(result) == {_GLM: (EnumHarnessRungRefusal.PROVIDER_QUOTA,)}
    assert lane.launches() == [_MODELS[_FLASH]]


async def test_a_reader_that_raises_is_not_read_as_no_limit(
    tmp_path: Path, stand_in_key: None
) -> None:
    lane = _Lane(tmp_path)

    def broken() -> ModelProviderQuotaSnapshot:
        raise OSError("record unread")

    result = await lane.request(pin=_FLASH, snapshot=broken)

    assert _refused(result) == {_FLASH: (EnumHarnessRungRefusal.QUOTA_UNREADABLE,)}
    assert lane.launches() == []


async def test_another_credential_answers_the_request_that_hit_the_limit(
    tmp_path: Path,
) -> None:
    lane = _Lane(tmp_path)

    result = await lane.request()

    assert lane.launches() == [_MODELS[_FLASH], _MODELS[_OTHER]]
    assert result.status == "completed"
    assert result.backend_id == _OTHER


async def test_an_unrecorded_limit_launches_no_second_plan_model(
    tmp_path: Path, stand_in_key: None
) -> None:
    lane = _Lane(tmp_path)

    class _Unrecorded(HandlerHarnessQuota):
        def observe(self, *_args: object) -> None:
            return None

    quota = _Unrecorded(
        agents=_AGENTS,
        snapshot=lambda: ModelProviderQuotaSnapshot.empty(as_of=datetime.now(UTC)),
        sink=lane.store,
        source=EnumProviderQuotaSource.INPROCESS_EFFECT,
    )
    handler = HandlerHarnessDelegation()

    result = await _call_of(lane, handler, quota).handle(call_request())

    assert lane.launches() == [_MODELS[_FLASH], _MODELS[_OTHER]]
    assert _refused(result)[_GLM] == (EnumHarnessRungRefusal.QUOTA_UNREADABLE,)


class _Published:
    def __init__(self) -> None:
        self.sent: list[ModelProviderQuotaObserved] = []

    def emit(self, observation: ModelProviderQuotaObserved) -> None:
        self.sent.append(observation)


def _observation(reset: datetime, **changes: object) -> ModelProviderQuotaObserved:
    now = datetime.now(UTC)
    values: dict[str, object] = {
        "event_id": uuid4(),
        "tenant_id": uuid4(),
        "credential_ref": "fixture.glm",
        "provider_id": "zai",
        "model_name": _MODELS[_FLASH],
        "outcome": "limit_hit",
        "disposition": "window_exhausted",
        "block_scope": "provider",
        "blocked_until": reset,
        "call_started_at": now,
        "observed_at": now,
        "source": EnumProviderQuotaSource.INPROCESS_EFFECT,
    }
    values.update(changes)
    return ModelProviderQuotaObserved.model_validate(values)


def _held(path: Path) -> list[datetime]:
    with sqlite3.connect(path) as db:
        rows = db.execute("SELECT blocked_until FROM provider_quota_state").fetchall()
    return [datetime.fromisoformat(value) for (value,) in rows]


def test_the_local_record_keeps_the_longest_block_and_one_row(
    tmp_path: Path, published: list[dict[str, object]]
) -> None:
    store = SqliteDatabaseAdapter(tmp_path / "delegation.sqlite")
    inner = _Published()
    record = HandlerLocalQuotaRecord(inner=inner, store=lambda: store)
    later, sooner = _soon() + timedelta(hours=2), _soon()
    first = _observation(later)

    record.emit(first)
    record.emit(first)
    record.emit(_observation(sooner, tenant_id=first.tenant_id))

    assert _held(store.db_path) == [later]
    assert len(inner.sent) == 3


@pytest.mark.parametrize(
    "condition", ["lane-overlay", "no-sqlite-store", "unreadable-store", "call-ok"]
)
def test_the_local_record_publishes_and_records_nothing_when_it_is_not_the_reader(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, condition: str
) -> None:
    path = tmp_path / "delegation.sqlite"
    store: object = SqliteDatabaseAdapter(path)
    observation = _observation(_soon())
    monkeypatch.delenv("ONEX_DATABASE_TOPOLOGY_PROFILE", raising=False)
    if condition == "lane-overlay":
        monkeypatch.setenv("ONEX_DATABASE_TOPOLOGY_PROFILE", "no-such-profile")
    elif condition == "no-sqlite-store":
        store = object()
    elif condition == "unreadable-store":
        path.write_bytes(b"this is not a database")
    else:
        observation = _observation(
            _soon(),
            outcome="call_ok",
            disposition=None,
            block_scope=None,
            blocked_until=None,
        )
    inner = _Published()

    HandlerLocalQuotaRecord(inner=inner, store=lambda: store).emit(observation)

    assert inner.sent == [observation]
    if condition != "unreadable-store":
        assert not path.exists()
