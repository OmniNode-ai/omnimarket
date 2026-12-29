# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The review key probe reads key values where the gateway reads them (OMN-27099).

Every key is a fixed fake string; no test reaches a provider or a settings store.
"""

from __future__ import annotations

import asyncio
import plistlib
from pathlib import Path
from typing import Any

import pytest

from omnimarket.enums.enum_delegation_failure_class import EnumDelegationFailureClass
from omnimarket.handlers.routing import gateway_key_values as key_values_module
from omnimarket.models.secret_store.model_secret_resolution_error import (
    SecretStoreRefusedError,
)
from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    HandlerRegistryUnits,
    load_units,
)
from tests.nodes.node_host_installer_registry_units.test_registry_units import (
    Recorder,
    make_checkout,
    request,
)
from tests.unit.nodes.node_claude_review_gateway_effect.test_claude_review_gateway import (
    _fail,
    _ok,
)
from tests.unit.nodes.node_claude_review_gateway_effect.test_review_key_credit_probe_omn24658 import (
    _ProbeWorld,
)

pytestmark = pytest.mark.unit

UNIT = "review-key-credit-probe"
STORE_INPUTS = tuple(
    f"ONEX_SETTINGS_STORE_{suffix}"
    for suffix in (
        "KIND",
        "ADDRESS",
        "PORT",
        "DATABASE",
        "KEY_PREFIX",
        "LOGIN",
        "PASSWORD",
    )
)


class _DeclaredStore:
    """The machine's declared secret store: the values it holds, or a refusal to answer."""

    values: dict[str, str] = {}
    refused: set[str] = set()

    async def get_secret(self, key: str) -> str | None:
        if key in self.refused:
            raise SecretStoreRefusedError("not read", outcome="unreachable")
        return self.values.get(key)


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _ProbeWorld:
    """Two catalogued keys, no value in the local table, a declared store holding both."""
    built = _ProbeWorld(tmp_path, monkeypatch)
    for ref in built.refs:
        asyncio.run(built.store.delete_secret(ref))
    monkeypatch.setattr(_DeclaredStore, "values", dict.fromkeys(built.refs, "sk-fake"))
    monkeypatch.setattr(_DeclaredStore, "refused", set())
    monkeypatch.setattr(key_values_module, "machine_store_declared", lambda: True)
    monkeypatch.setattr(key_values_module, "NodeSecretStore", _DeclaredStore)
    return built


def test_a_key_held_only_by_the_declared_store_is_sent_and_reported(
    world: _ProbeWorld,
) -> None:
    world.outcomes[:] = [_ok(), _fail(EnumDelegationFailureClass.PROVIDER_BILLING)]
    result = world.run()
    assert result.exit_code == 0, result.output
    assert "key-a funded" in result.output
    assert "key-b out_of_credit" in result.output
    assert len(world.requests) == 2
    assert "sk-fake" not in result.output


def test_a_key_without_a_value_is_missing_and_is_not_sent(world: _ProbeWorld) -> None:
    del _DeclaredStore.values[world.refs[1]]
    world.outcomes[:] = [_ok()]
    result = world.run()
    assert result.exit_code == 0, result.output
    assert "key-a funded" in result.output
    assert "key-b missing" in result.output
    assert "refused" not in result.output
    assert len(world.requests) == 1


def test_a_store_that_does_not_answer_says_nothing_about_the_key(
    world: _ProbeWorld,
) -> None:
    _DeclaredStore.refused.add(world.refs[1])
    world.outcomes[:] = [_ok()]
    result = world.run()
    assert result.exit_code == 0, result.output
    assert "key-b unreachable" in result.output


@pytest.mark.parametrize(
    ("failure", "message"),
    [
        (
            EnumDelegationFailureClass.PROVIDER_BILLING,
            "claude_credit_limit: our own daily limit",
        ),
        (
            EnumDelegationFailureClass.MODEL_UNAVAILABLE,
            "claude_credit_counter_unavailable: no counter",
        ),
    ],
)
def test_a_call_our_own_guard_stopped_is_not_a_reading_of_the_key(
    world: _ProbeWorld, failure: EnumDelegationFailureClass, message: str
) -> None:
    world.outcomes[:] = [_ok(), _fail(failure, message)]
    result = world.run()
    assert result.exit_code == 0, result.output
    assert "key-b unreachable" in result.output
    assert "out_of_credit" not in result.output


def test_the_scheduled_unit_names_the_settings_store_and_the_counter_address(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "omnimarket.nodes.node_host_installer_registry_units.handlers."
        "handler_registry_units.interpreter_present",
        lambda path: path == "/opt/homebrew/bin/python3.13",
    )
    monkeypatch.setattr(
        "shutil.which", lambda name: "/usr/bin/uv" if name == "uv" else None
    )
    unit: dict[str, Any] = load_units()[UNIT]
    branch = tmp_path / "branch"
    revision = make_checkout(branch, entry=unit["entry_file"])
    built = HandlerRegistryUnits(Recorder()).handle(
        request(
            tmp_path,
            unit=UNIT,
            mode="dry-run",
            project_path=str(branch),
            expected_revision=revision,
            path_overrides={"ONEX_SKILL_OVERLAY_ROOTS": str(tmp_path / "o")},
            ledger_path=str(tmp_path / "ledger.md"),
        )
    )
    assert built.status == "success", built.stderr
    words = plistlib.loads(built.rendered.encode("utf-8"))["ProgramArguments"]
    reader = next(
        i for i, w in enumerate(words) if w.endswith("runtime_host_store_env.py")
    )
    command = words.index("--", reader)
    named = dict(w.split("=", 1) for w in words[reader:command] if "=" in w)
    assert {name: named[name] for name in STORE_INPUTS} == {
        name: name for name in STORE_INPUTS
    }
    assert named["OMNINODE_INTERNAL_DB_URL"].endswith("_OMNINODE_INTERNAL_DB_URL")
    assert words[command + 1] == "/usr/bin/uv"
    assert "OMNINODE_INTERNAL_DB_URL" not in unit["environment"]
