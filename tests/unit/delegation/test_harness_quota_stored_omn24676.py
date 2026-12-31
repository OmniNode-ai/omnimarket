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
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pytest
import yaml
from pydantic import SecretStr

from omnimarket.enums.enum_harness_rung_refusal import EnumHarnessRungRefusal
from omnimarket.events.provider_quota import (
    EnumProviderQuotaSource,
    ModelProviderQuotaObserved,
)
from omnimarket.inference.provider_quota_state import (
    ModelProviderQuotaSnapshot,
    SqliteProviderQuotaReader,
    read_provider_quota_snapshot,
)
from omnimarket.models.delegation.model_delegation_routing_overlay import (
    ModelDelegationRoutingOverlay,
)
from omnimarket.models.model_harness_backend_call import ModelHarnessBackendCallResult
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_harness_backend_call import (
    HandlerHarnessBackendCall,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_harness_process_runner import (
    HandlerHarnessProcessRunner,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_harness_quota import (
    HandlerHarnessQuota,
)
from omnimarket.nodes.node_projection_provider_quota.handlers import (
    HandlerProjectionProviderQuota,
)
from omnimarket.nodes.node_projection_provider_quota.models import (
    ModelProviderQuotaProjectionRequest,
)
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
