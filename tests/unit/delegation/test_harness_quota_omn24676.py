# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Quota admission before a Claude GLM harness attempt (OMN-24676)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest

from omnimarket.enums.enum_harness_rung_refusal import EnumHarnessRungRefusal
from omnimarket.events.provider_quota import (
    PROVIDER_WIDE_MODEL_SCOPE,
    EnumProviderQuotaSource,
)
from omnimarket.inference.provider_quota_observation import (
    ProtocolProviderQuotaObservationSink,
)
from omnimarket.inference.provider_quota_state import (
    ModelProviderQuotaBlock,
    ModelProviderQuotaSnapshot,
)
from omnimarket.models.model_harness_backend_call import ModelHarnessBackendCallResult
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_harness_backend_call import (
    HandlerHarnessBackendCall,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_harness_quota import (
    HandlerHarnessQuota,
)
from tests.unit.delegation.harness_support_omn26219 import (
    GLM_ORIGIN,
    AcceptAllGate,
    ListCostSink,
    ScriptedRunner,
    call_request,
    load_overlay,
    receipt,
)

pytestmark = pytest.mark.unit

_NOW = datetime(2026, 12, 1, tzinfo=UTC)
_REF = "fixture.glm"
_BACKENDS = load_overlay().backend_by_id()
_FLASH = next(i for i in _BACKENDS if i.endswith("glm-flash"))
_GLM = next(i for i in _BACKENDS if i.endswith("-glm"))
_SONNET = next(i for i in _BACKENDS if i.endswith("sonnet"))


def _snapshot(
    *,
    provider: str = "zai",
    scope: str = PROVIDER_WIDE_MODEL_SCOPE,
    until: datetime = _NOW + timedelta(minutes=1),
    ref: str = _REF,
) -> ModelProviderQuotaSnapshot:
    block = ModelProviderQuotaBlock(
        provider_id=provider,
        credential_ref=ref,
        model_scope=scope,
        disposition="disable_until_reset"
        if scope == PROVIDER_WIDE_MODEL_SCOPE
        else "cooldown",
        blocked_until=until,
    )
    return ModelProviderQuotaSnapshot(
        tenant_id=None, as_of=_NOW, readable=True, blocks=(block,)
    )


async def _call(
    snapshot: ModelProviderQuotaSnapshot,
    *,
    pin: str | None,
    expected_runs: list[str],
) -> ModelHarnessBackendCallResult:
    runner = ScriptedRunner([receipt("def add(a, b): return a + b")])
    costs = ListCostSink()
    sink = Mock(spec=ProtocolProviderQuotaObservationSink)
    handler = HandlerHarnessBackendCall(
        runner=runner,
        gate=AcceptAllGate(),
        cost_sink=costs,
        overlay=load_overlay(),
        quota=HandlerHarnessQuota(
            agents={
                "claude-glm": {
                    "env": {"ANTHROPIC_BASE_URL": f"{GLM_ORIGIN}/api/anthropic"},
                    "secret_env": {"ANTHROPIC_AUTH_TOKEN": _REF},
                }
            },
            snapshot=lambda: snapshot,
            sink=sink,
            source=EnumProviderQuotaSource.INPROCESS_EFFECT,
        ),
    )
    result = await handler.handle(call_request(pinned_backend_id=pin))
    assert runner.ran == expected_runs
    assert [row.backend_id for row in result.attempts] == expected_runs
    assert costs.records == list(result.attempts)
    sink.emit.assert_not_called()
    return result


@pytest.mark.parametrize(
    ("snapshot", "reason"),
    [
        (_snapshot(), EnumHarnessRungRefusal.PROVIDER_QUOTA),
        (
            ModelProviderQuotaSnapshot.unknown(as_of=_NOW, reason="projection offline"),
            EnumHarnessRungRefusal.QUOTA_UNREADABLE,
        ),
    ],
    ids=["active-provider-block", "unreadable"],
)
async def test_pinned_glm_refuses_before_any_attempt(
    snapshot: ModelProviderQuotaSnapshot, reason: EnumHarnessRungRefusal
) -> None:
    result = await _call(snapshot, pin=_FLASH, expected_runs=[])
    assert result.status == "refused"
    assert not result.ok
    assert [(r.backend_id, r.refusals) for r in result.refused_rungs] == [
        (_FLASH, (reason,))
    ]


async def test_unpinned_model_cooldown_skips_flash_without_charging_an_attempt() -> (
    None
):
    result = await _call(
        _snapshot(scope=str(_BACKENDS[_FLASH].model_name)),
        pin=None,
        expected_runs=[_GLM],
    )
    assert result.status == "completed"
    assert result.backend_id == _GLM
    assert result.attempts[0].attempt == 1
    assert {r.backend_id: r.refusals for r in result.refused_rungs} == {
        _FLASH: (EnumHarnessRungRefusal.PROVIDER_QUOTA,),
        _SONNET: (EnumHarnessRungRefusal.NOT_PIN_ROUTABLE,),
    }


async def test_provider_block_skips_both_glm_models_and_preserves_pin_only_rule() -> (
    None
):
    result = await _call(_snapshot(), pin=None, expected_runs=[])
    assert result.status == "refused"
    assert {r.backend_id: r.refusals for r in result.refused_rungs} == {
        _FLASH: (EnumHarnessRungRefusal.PROVIDER_QUOTA,),
        _GLM: (EnumHarnessRungRefusal.PROVIDER_QUOTA,),
        _SONNET: (EnumHarnessRungRefusal.NOT_PIN_ROUTABLE,),
    }


@pytest.mark.parametrize(
    "snapshot",
    [
        _snapshot(provider="zai-general"),
        _snapshot(ref="fixture.other"),
        _snapshot(until=_NOW),
    ],
    ids=["other-provider", "other-reference", "at-reset"],
)
async def test_unrelated_or_expired_block_permits_glm(
    snapshot: ModelProviderQuotaSnapshot,
) -> None:
    result = await _call(snapshot, pin=_FLASH, expected_runs=[_FLASH])
    assert result.status == "completed"
    assert result.refused_rungs == ()


async def test_unreadable_glm_quota_does_not_bar_ordinary_claude() -> None:
    snapshot = ModelProviderQuotaSnapshot.unknown(
        as_of=_NOW, reason="projection offline"
    )
    result = await _call(snapshot, pin=_SONNET, expected_runs=[_SONNET])
    assert result.status == "completed"
    assert result.refused_rungs == ()


async def test_first_limit_is_projectable_and_blocks_the_next_model_before_projection() -> (
    None
):
    from unittest.mock import patch
    from uuid import UUID

    from omnimarket.inference.provider_quota_state import quota_domain_for_endpoint
    from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_claude_harness_receipt import (
        HandlerClaudeHarnessReceipt,
    )
    from omnimarket.nodes.node_llm_delegation_call_effect.models.model_claude_harness_receipt_request import (
        ModelClaudeHarnessReceiptRequest,
    )

    url = f"{GLM_ORIGIN}/api/anthropic"
    assert (
        quota_domain_for_endpoint(url)
        == quota_domain_for_endpoint(
            f"{GLM_ORIGIN}/api/coding/paas/v4/chat/completions"
        )
        == "zai"
    )
    first = HandlerClaudeHarnessReceipt().handle(
        ModelClaudeHarnessReceiptRequest(
            stdout='{"type":"result","is_error":true,"total_cost_usd":"NaN","result":"[1308][Usage limit reached for 5 hour. Your limit will reset at 2026-12-31 16:37:47]"}',
            exit_code=1,
            wall_seconds=0.1,
            glm=True,
        )
    )
    assert first.exit_cause == "provider_quota"
    assert first.cost_usd is None
    runner = ScriptedRunner([first])
    costs = ListCostSink()
    sink = Mock(spec=ProtocolProviderQuotaObservationSink)
    tenant = UUID(int=31)
    now = datetime(2026, 12, 31, 7, 0, tzinfo=UTC)
    request = call_request()
    empty = ModelProviderQuotaSnapshot(tenant_id=tenant, as_of=now, readable=True)
    handler = HandlerHarnessBackendCall(
        runner=runner,
        gate=AcceptAllGate(),
        cost_sink=costs,
        overlay=load_overlay(),
        quota=HandlerHarnessQuota(
            agents={
                "claude-glm": {
                    "env": {"ANTHROPIC_BASE_URL": url},
                    "secret_env": {"ANTHROPIC_AUTH_TOKEN": _REF},
                }
            },
            snapshot=lambda: empty,
            sink=sink,
            source=EnumProviderQuotaSource.INPROCESS_EFFECT,
        ),
    )
    with (
        patch(
            "omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_harness_quota.datetime"
        ) as clock,
        patch(
            "omnimarket.inference.provider_quota_observation.resolve_quota_tenant",
            return_value=tenant,
        ),
    ):
        clock.now.return_value = now
        result = await handler.handle(request)
    sink.emit.assert_called_once()
    event = sink.emit.call_args.args[0]
    assert event.provider_id == "zai"
    assert event.credential_ref == _REF
    assert event.tenant_id == tenant
    assert event.correlation_id == request.request_id
    assert event.block_scope == "provider"
    assert event.provider_code == "1308"
    assert event.blocked_until == datetime(2026, 12, 31, 8, 37, 47, tzinfo=UTC)
    assert runner.ran == [_FLASH]
    assert result.status == "rejected"
    assert len(costs.records) == 1
    assert any(
        row.backend_id == _GLM
        and row.refusals == (EnumHarnessRungRefusal.PROVIDER_QUOTA,)
        for row in result.refused_rungs
    )


async def test_hand_over_from_a_second_harness_skips_the_stored_plan_limit() -> None:
    second = next(i for i in _BACKENDS if i.endswith("grok-build"))
    overlay = load_overlay()
    open_to_unpinned = tuple(
        b.model_copy(update={"explicit_pin_only": False})
        if b.backend_id == _SONNET
        else b
        for b in overlay.harness_backends
    )
    runner = ScriptedRunner(
        [receipt(cause="not_logged_in"), receipt("def add(a, b): return a + b")]
    )
    costs = ListCostSink()
    handler = HandlerHarnessBackendCall(
        runner=runner,
        gate=AcceptAllGate(),
        cost_sink=costs,
        overlay=overlay.model_copy(update={"harness_backends": open_to_unpinned}),
        quota=HandlerHarnessQuota(
            agents={
                "claude-glm": {
                    "env": {"ANTHROPIC_BASE_URL": f"{GLM_ORIGIN}/api/anthropic"},
                    "secret_env": {"ANTHROPIC_AUTH_TOKEN": _REF},
                }
            },
            snapshot=_snapshot,
            sink=Mock(spec=ProtocolProviderQuotaObservationSink),
            source=EnumProviderQuotaSource.INPROCESS_EFFECT,
        ),
    )
    result = await handler.handle(call_request(pinned_backend_id=second))
    assert runner.ran == [second, _SONNET]
    assert [(a.backend_id, a.attempt) for a in result.attempts] == [
        (second, 1),
        (_SONNET, 2),
    ]
    assert costs.records == list(result.attempts)
    assert {r.backend_id: r.refusals for r in result.refused_rungs}.items() >= {
        _FLASH: (EnumHarnessRungRefusal.PROVIDER_QUOTA,),
        _GLM: (EnumHarnessRungRefusal.PROVIDER_QUOTA,),
    }.items()
    assert (result.status, result.backend_id) == ("completed", _SONNET)
