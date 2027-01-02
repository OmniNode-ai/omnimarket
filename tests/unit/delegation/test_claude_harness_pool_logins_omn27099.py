# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A Claude harness tier can run on every pool login the secret store holds, in turn (OMN-27099).

RULING 2026-12-16T01:53:28Z: every Claude credential the store holds is reachable through onex
delegate on this machine. A tier whose ``credential_order`` names ``pool`` lists the pool's logins
in the store, reads each one's token by reference at run time into the child's
``CLAUDE_CODE_OAUTH_TOKEN`` alone, and moves to the next login when one is refused for its usage
limit. No token reaches a receipt, and none is written to disk. Exemplar:
tests/unit/delegation/test_claude_harness_api_key_tier_omn26219.py.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest

from omnimarket.models.overlay_documents.model_claude_harness_tiers_overlay import (
    ModelClaudeHarnessTier,
)
from omnimarket.nodes.node_claude_token_pool_effect.handlers.adapter_pool_token_reader import (
    PoolTokenStoreReader,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_harness_process_runner import (
    HandlerHarnessProcessRunner,
)
from tests.unit.delegation.harness_support_omn26219 import (
    TierSettings,
    load_overlay,
    tier_row,
)

pytestmark = pytest.mark.unit

SONNET = (
    load_overlay()
    .backend_by_id()[load_overlay().tier_by_name()["harness_sonnet"].backend_id]
    .backend_id
)
# Not real tokens: the fake claude below answers by which one it was handed.
LIMITED = "tok-limited-not-a-real-value"
GOOD = "tok-good-not-a-real-value"
# Measured 2026-12-16T04:15Z: one pool login's organization had disabled subscription access for Claude Code.
DISABLED = "tok-disabled-not-a-real-value"


class Environment:
    def __init__(self, path: Path, extra: dict[str, str] | None = None) -> None:
        self._path = path
        self._extra = extra or {}

    def environment(self) -> dict[str, str]:
        return {
            "PATH": f"{self._path}:{os.environ['PATH']}",
            "HOME": str(self._path),
            **self._extra,
        }


class FakePool(PoolTokenStoreReader):
    """The store's pool logins, by label; records the labels read, never a value."""

    def __init__(self, tokens: dict[str, str], *, declared: bool = True) -> None:
        super().__init__()
        self._tokens = tokens
        self._declared = declared
        self.read: list[str] = []

    def declared(self) -> bool:
        return self._declared

    async def labels(self) -> tuple[str, ...]:
        return tuple(sorted(self._tokens))

    async def get(self, label: str) -> str | None:
        self.read.append(label)
        return self._tokens.get(label)


def fake_claude(directory: Path) -> Path:
    """A claude whose login is the token it is handed: a limited token is refused for its usage limit."""
    seen = directory / "launches.jsonl"
    script = directory / "claude"
    script.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        "sys.stdin.read()\n"
        "token = os.environ.get('CLAUDE_CODE_OAUTH_TOKEN')\n"
        f"open({str(seen)!r}, 'a').write(json.dumps({{'token': token}}) + '\\n')\n"
        "if token is None or 'limited' in token:\n"
        "    print(json.dumps({'type': 'result', 'result': 'Claude usage limit reached', 'is_error': True}))\n"
        "    sys.exit(1)\n"
        "if 'disabled' in token:\n"
        "    print(json.dumps({'type': 'result', 'is_error': True, 'result': 'Your organization has disabled'\n"
        "      ' Claude subscription access for Claude Code'}))\n"
        "    sys.exit(1)\n"
        "print(json.dumps({'type': 'result', 'result': 'ok', 'is_error': False,\n"
        "  'usage': {'input_tokens': 3, 'output_tokens': 2},\n"
        "  'modelUsage': {'vendor-model-z': {'inputTokens': 3, 'outputTokens': 2}}}))\n"
    )
    script.chmod(0o700)
    return seen


def launches(seen: Path) -> list[str | None]:
    if not seen.exists():
        return []
    return [json.loads(line)["token"] for line in seen.read_text().splitlines()]


def sonnet() -> Any:
    overlay = load_overlay()
    return overlay.backend_by_id()[overlay.tier_by_name()["harness_sonnet"].backend_id]


def runner(
    tmp_path: Path,
    pool: FakePool,
    order: list[str],
    *,
    start: int = 0,
    extra: dict[str, str] | None = None,
) -> HandlerHarnessProcessRunner:
    return HandlerHarnessProcessRunner(
        environment=Environment(tmp_path, extra),
        agents={"claude": {}},
        settings=TierSettings({SONNET: tier_row(order, "medium")}),
        pool=pool,
        pool_start=lambda count: start % count,
    )


def test_the_tier_setting_accepts_pool() -> None:
    row = ModelClaudeHarnessTier.model_validate({"credential_order": ["pool"]})
    assert row.credential_order == ["pool"]


async def test_a_limited_pool_login_moves_to_the_next(tmp_path: Path) -> None:
    seen = fake_claude(tmp_path)
    pool = FakePool({"acct-a": LIMITED, "acct-b": GOOD, "acct-c": GOOD})
    got = await runner(tmp_path, pool, ["pool"]).run(sonnet(), "p", 20)
    assert got.exit_cause == "completed"
    assert got.answer == "ok"
    # acct-a is limited and acct-b answers; acct-c is never read
    assert launches(seen) == [LIMITED, GOOD]
    assert pool.read == ["acct-a", "acct-b"]
    dumped = got.model_dump_json()
    assert LIMITED not in dumped
    assert GOOD not in dumped


async def test_the_turn_starts_at_the_drawn_login_and_wraps(tmp_path: Path) -> None:
    seen = fake_claude(tmp_path)
    pool = FakePool({"acct-a": GOOD, "acct-b": LIMITED})
    got = await runner(tmp_path, pool, ["pool"], start=1).run(sonnet(), "p", 20)
    assert got.exit_cause == "completed"
    # the draw starts at the second login (limited), then wraps to the first
    assert pool.read == ["acct-b", "acct-a"]
    assert launches(seen) == [LIMITED, GOOD]


async def test_every_pool_login_limited_is_refused_by_label(tmp_path: Path) -> None:
    fake_claude(tmp_path)
    pool = FakePool({"acct-a": LIMITED, "acct-z": LIMITED})
    got = await runner(tmp_path, pool, ["pool"]).run(sonnet(), "p", 20)
    assert got.exit_cause == "not_logged_in"
    assert "acct-a" in got.detail
    assert "acct-z" in got.detail
    assert "tok-" not in got.detail


async def test_no_store_declared_refuses_the_pool_by_name(tmp_path: Path) -> None:
    seen = fake_claude(tmp_path)
    pool = FakePool({"acct-b": GOOD}, declared=False)
    got = await runner(tmp_path, pool, ["pool"]).run(sonnet(), "p", 20)
    assert got.exit_cause == "not_logged_in"
    assert "pool" in got.detail
    assert launches(seen) == []


async def test_subscription_first_then_the_pool(tmp_path: Path) -> None:
    seen = fake_claude(tmp_path)
    pool = FakePool({"acct-b": GOOD})
    got = await runner(tmp_path, pool, ["subscription", "pool"]).run(sonnet(), "p", 20)
    assert got.exit_cause == "completed"
    # the subscription launch carries no pool token and is limited; the pool login answers
    assert launches(seen) == [None, GOOD]


async def test_each_pool_launch_carries_its_own_token_not_an_inherited_one(
    tmp_path: Path,
) -> None:
    seen = fake_claude(tmp_path)
    pool = FakePool({"acct-a": LIMITED, "acct-b": GOOD})
    inherited = {"CLAUDE_CODE_OAUTH_TOKEN": "tok-good-inherited"}
    got = await runner(tmp_path, pool, ["pool"], extra=inherited).run(sonnet(), "p", 20)
    assert got.exit_cause == "completed"
    assert launches(seen) == [LIMITED, GOOD]


async def test_a_login_whose_organization_disabled_subscription_access_moves_on(
    tmp_path: Path,
) -> None:
    seen = fake_claude(tmp_path)
    pool = FakePool({"acct-a": DISABLED, "acct-b": GOOD})
    got = await runner(tmp_path, pool, ["pool"]).run(sonnet(), "p", 20)
    assert got.exit_cause == "completed"
    assert launches(seen) == [DISABLED, GOOD]
