# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The Grok Build harness backend: pin only, signed-in plan only, typed refusals (OMN-28950)."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from omnimarket.enums.enum_harness_login_reason import EnumHarnessLoginReason
from omnimarket.enums.enum_harness_rung_refusal import EnumHarnessRungRefusal
from omnimarket.models.delegation.wire.model_bifrost_delegation_config import (
    ModelDelegationBackendConfig,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_harness_backend_call import (
    HandlerHarnessBackendCall,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_harness_delegation import (
    HandlerHarnessDelegation,
)
from omnimarket.nodes.node_llm_delegation_call_effect.models.model_harness_backend_call import (
    ModelHarnessRunReceipt,
)
from tests.unit.delegation.harness_support_omn26219 import (
    AcceptAllGate,
    ListCostSink,
    TierSettings,
    call_request,
    load_overlay,
    open_quota,
    receipt,
    tier_row,
)

pytestmark = pytest.mark.unit

BACKEND_ID = "harness-grok-build"

_ANSWERS = """import json, sys
args = sys.argv[1:]
assert args[args.index("--model") + 1] == "grok-4.6"
assert open(args[args.index("--prompt-file") + 1]).read().startswith("Write")
assert sys.stdin.read() == ""
print(json.dumps({"text": "the answer", "stopReason": "end_turn",
                  "usage": {"input_tokens": 12, "output_tokens": 4},
                  "modelUsage": {"grok-4.6-served": {"outputTokens": 4}}}))
"""


class Environment:
    def __init__(self, home: Path, extra: dict[str, str] | None = None) -> None:
        self._home = home
        self._extra = extra or {}

    def environment(self) -> dict[str, str]:
        return {
            "PATH": f"{self._home}/bin:/usr/bin:/bin",
            "HOME": str(self._home),
            **self._extra,
        }


def _home(tmp_path: Path, body: str = _ANSWERS, *, signed_in: bool = True) -> Path:
    """A home with a stand-in ``grok`` that leaves a mark each time it is launched."""
    (tmp_path / "bin").mkdir()
    script = tmp_path / "bin" / "grok"
    script.write_text(
        f"#!{sys.executable}\nopen({str(tmp_path / 'launched')!r}, 'w').close()\n{body}"
    )
    script.chmod(0o700)
    if signed_in:
        (tmp_path / ".grok").mkdir()
        # Not a token: only the file's existence is read.
        (tmp_path / ".grok" / "auth.json").write_text("")
    return tmp_path


def _settings(limit: int | None = 2, order: str = "subscription") -> TierSettings:
    row: dict[str, Any] = tier_row([order])
    if limit is not None:
        row["max_concurrent_jobs"] = limit
    return TierSettings({BACKEND_ID: row})


def _runner(
    home: Path,
    *,
    settings: TierSettings | None = None,
    extra: dict[str, str] | None = None,
) -> HandlerHarnessDelegation:
    return HandlerHarnessDelegation().front_grok_build(
        inner=_OtherRungsAnswer(),
        environment=Environment(home, extra),
        settings=settings or _settings(),
        slots=home / "slots",
    )


def _backend() -> ModelDelegationBackendConfig:
    return load_overlay().backend_by_id()[BACKEND_ID]


class _OtherRungsAnswer:
    """The real Grok Build path; every other harness of the chain is signed in and answers."""

    async def run(
        self,
        backend: ModelDelegationBackendConfig,
        prompt: str,
        timeout_seconds: float,
    ) -> ModelHarnessRunReceipt:
        return receipt("next rung answer")


def _runner(
    home: Path,
    *,
    settings: TierSettings | None = None,
    extra: dict[str, str] | None = None,
) -> HandlerHarnessDelegation:
    return HandlerHarnessDelegation().front_grok_build(
        inner=_OtherRungsAnswer(),
        environment=Environment(home, extra),
        settings=settings or _settings(),
        slots=home / "slots",
    )


def _backend() -> ModelDelegationBackendConfig:
    return load_overlay().backend_by_id()[BACKEND_ID]


def _call(
    runner: HandlerHarnessDelegation, sink: ListCostSink
) -> HandlerHarnessBackendCall:
    return HandlerHarnessBackendCall(
        runner=runner,
        gate=AcceptAllGate(),
        cost_sink=sink,
        overlay=load_overlay(),
        quota=open_quota(),
    )


def test_backend_is_explicit_pin_only() -> None:
    assert _backend().explicit_pin_only is True
    with pytest.raises(ValidationError, match="must be explicit_pin_only"):
        ModelDelegationBackendConfig.model_validate(
            {**_backend().model_dump(), "explicit_pin_only": False}
        )


async def test_receipt_names_model_duration_and_tokens(tmp_path: Path) -> None:
    sink = ListCostSink()
    result = await _call(_runner(_home(tmp_path)), sink).handle(
        call_request(pinned_backend_id=BACKEND_ID)
    )
    assert (result.status, result.content) == ("completed", "the answer")
    [record] = result.attempts
    assert record.model_name == "grok-4.6-served"
    assert record.wall_seconds > 0
    assert (record.tokens_in, record.tokens_out, record.cost_usd) == (12, 4, None)


@pytest.mark.parametrize("variable", ["XAI_API_KEY", "GROK_CODE_XAI_API_KEY"])
async def test_api_key_in_the_environment_is_refused_by_name(
    tmp_path: Path, variable: str
) -> None:
    home = _home(tmp_path)
    sink = ListCostSink()
    result = await _call(
        _runner(home, extra={variable: "not-a-real-value"}), sink
    ).handle(call_request(pinned_backend_id=BACKEND_ID))
    assert result.ok is False
    assert [a.exit_cause for a in result.attempts] == ["api_key_login_refused"]
    assert variable in result.detail
    assert "not-a-real-value" not in result.model_dump_json()
    assert not (home / "launched").exists()


async def test_api_key_in_the_grok_config_is_refused(tmp_path: Path) -> None:
    home = _home(tmp_path)
    (home / ".grok" / "config.toml").write_text('[model.x]\nenv_key = "SOME_NAME"\n')
    got = await _runner(home).run(_backend(), "p", 20)
    assert got.exit_cause == "api_key_login_refused"
    assert not (home / "launched").exists()


async def test_not_signed_in_is_a_typed_refusal_and_the_next_rung(
    tmp_path: Path,
) -> None:
    home = _home(tmp_path, signed_in=False)
    runner = _runner(home)
    assert await runner.missing_sign_in(_backend()) == (
        EnumHarnessLoginReason.SUBSCRIPTION_LOGIN_UNUSABLE,
    )
    sink = ListCostSink()
    result = await _call(runner, sink).handle(
        call_request(pinned_backend_id=BACKEND_ID)
    )
    refused = {r.backend_id: r.refusals for r in result.refused_rungs}
    assert refused[BACKEND_ID] == (EnumHarnessRungRefusal.NOT_SIGNED_IN,)
    assert (result.ok, result.content) == (True, "next rung answer")
    assert BACKEND_ID not in [a.backend_id for a in result.attempts]
    assert not (home / "launched").exists()


async def test_sign_in_asked_for_at_run_time_goes_to_the_next_rung(
    tmp_path: Path,
) -> None:
    home = _home(
        tmp_path,
        "import sys\nsys.stderr.write('Please run grok login')\nsys.exit(1)\n",
    )
    result = await _call(_runner(home), ListCostSink()).handle(
        call_request(pinned_backend_id=BACKEND_ID)
    )
    first, *rest = result.attempts
    assert (first.backend_id, first.exit_cause) == (BACKEND_ID, "not_logged_in")
    assert [a.accepted for a in rest] == [True]
    assert result.ok is True


async def test_sign_in_prompt_that_waits_is_killed_and_typed(tmp_path: Path) -> None:
    home = _home(
        tmp_path,
        "import sys, time\nsys.stderr.write('open https://auth.x.ai/device')\n"
        "sys.stderr.flush()\ntime.sleep(30)\n",
    )
    got = await _runner(home).run(_backend(), "p", 3)
    assert got.exit_cause == "not_logged_in"


async def test_a_silent_hang_ends_at_the_deadline(tmp_path: Path) -> None:
    home = _home(tmp_path, "import time\ntime.sleep(30)\n")
    got = await _runner(home).run(_backend(), "p", 0.5)
    assert got.exit_cause == "timeout"


async def test_a_plain_failure_stays_on_the_pin(tmp_path: Path) -> None:
    home = _home(tmp_path, "import sys\nsys.exit(1)\n")
    result = await _call(_runner(home), ListCostSink()).handle(
        call_request(pinned_backend_id=BACKEND_ID)
    )
    assert [a.backend_id for a in result.attempts] == [BACKEND_ID]


async def test_another_login_source_is_not_inherited(tmp_path: Path) -> None:
    home = _home(
        tmp_path,
        "import json, os\n"
        "print(json.dumps({'text': os.environ.get('GROK_AUTH_PROVIDER_COMMAND', 'none')}))\n",
    )
    runner = _runner(home, extra={"GROK_AUTH_PROVIDER_COMMAND": "/bin/false"})
    got = await runner.run(_backend(), "p", 20)
    assert got.answer == "none"


@pytest.mark.parametrize(
    "settings",
    [
        TierSettings({}),
        _settings(limit=None),
        _settings(order="api_key"),
    ],
)
async def test_undeclared_settings_refuse_without_a_launch(
    tmp_path: Path, settings: TierSettings
) -> None:
    home = _home(tmp_path)
    got = await _runner(home, settings=settings).run(_backend(), "p", 20)
    assert got.exit_cause == "credential_refused"
    assert not (home / "launched").exists()


async def test_the_job_limit_refuses_the_run_over_it(tmp_path: Path) -> None:
    import asyncio

    home = _home(tmp_path, "import time\ntime.sleep(30)\n")
    runner = _runner(home, settings=_settings(limit=1))
    first = asyncio.create_task(runner.run(_backend(), "p", 5))
    for _ in range(200):
        if (home / "launched").exists():
            break
        await asyncio.sleep(0.02)
    second = await runner.run(_backend(), "p", 5)
    assert second.exit_cause == "startup_refused"
    assert "max_concurrent_jobs" in second.detail
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
