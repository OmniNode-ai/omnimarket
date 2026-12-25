# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27470: the account-optional flag is read from a real settings store at the first-run and launcher gates.

Unlike the flag test beside it, nothing here replaces the overlay reader: a real in-memory settings store holds the
record, the declared-store resolver hands it to the real reader, and the launcher gate and the first-run gate are called
as the beta user's install path calls them. Flag on: no sign-in line, no identity provider request. Off or no record: the
account is asked for.
"""

from __future__ import annotations

import asyncio
import importlib
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
import yaml

from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore

pytestmark = pytest.mark.unit

Install = Callable[[InMemoryOverlayStore], None]

LAUNCHER = "omnimarket.nodes.node_onex_sign_in_effect.launcher"
SETTINGS = "omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_settings"
CLI = "omnimarket.nodes.node_onex_sign_in_effect.cli"
LINE = "Sign in first: run onex login."
CONTRACT = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_onex_sign_in_effect/contract.yaml"
)


def _store_holding(value: bool | None) -> InMemoryOverlayStore:
    store = InMemoryOverlayStore()
    if value is not None:
        asyncio.run(
            store.write_version(
                {
                    "overlay_id": "node_onex_sign_in_effect",
                    "document": {"account_optional_for_local_use": value},
                    "loaded_at": datetime.now(UTC).isoformat(),
                }
            )
        )
    return store


@pytest.fixture
def declared(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Install:
    """Install ``store`` as the process's declared settings store; the real reader then reads it."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("ONEX_ENVIRONMENTS_FILE", raising=False)
    source = importlib.import_module(
        "omnimarket.handlers.overlay_store.declared_source"
    )

    def install(store: InMemoryOverlayStore) -> None:
        def resolve(*_args: object, **_kwargs: object) -> InMemoryOverlayStore:
            return store

        monkeypatch.setattr(source, "resolve_declared_overlay_store", resolve)

    return install


@pytest.fixture
def gate_on(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    document = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    document["config"]["sign_in"]["require_cloud_sign_in_for_local_commands"] = True
    path = tmp_path / "contract_gate.yaml"
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    monkeypatch.setattr(importlib.import_module(SETTINGS), "CONTRACT_PATH", path)


def _delegate(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> tuple[int, str, list[list[str]]]:
    launcher = importlib.import_module(LAUNCHER)
    handed: list[list[str]] = []
    monkeypatch.setattr(launcher, "hand_over", lambda args: handed.append(list(args)))
    code = 0
    try:
        launcher.main(["delegate", "task"])
    except SystemExit as stop:
        code = stop.code if isinstance(stop.code, int) else 1
    seen = capsys.readouterr()
    return code, seen.out + seen.err, handed


@pytest.fixture
def no_network(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    seen: list[str] = []

    def refuse(
        self: httpx.Client, request: httpx.Request, **kw: object
    ) -> httpx.Response:
        seen.append(str(request.url))
        raise AssertionError(f"identity provider contacted: {request.url}")

    monkeypatch.setattr(httpx.Client, "send", refuse)
    return seen


@pytest.mark.usefixtures("gate_on")
def test_real_store_flag_on_runs_local_delegation_with_no_sign_in(
    declared: Install,
    no_network: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    declared(_store_holding(True))
    code, shown, handed = _delegate(monkeypatch, capsys)
    assert code == 0, shown
    assert LINE not in shown
    assert handed == [["delegate", "task"]]
    assert no_network == []


@pytest.mark.usefixtures("gate_on")
@pytest.mark.parametrize("stored", [False, None])
def test_real_store_flag_off_or_unset_keeps_the_refusal(
    stored: bool | None,
    declared: Install,
    no_network: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    declared(_store_holding(stored))
    code, shown, handed = _delegate(monkeypatch, capsys)
    assert code != 0
    assert shown.strip() == LINE
    assert handed == []


def test_real_store_first_run_gate_follows_the_flag(
    declared: Install, monkeypatch: pytest.MonkeyPatch
) -> None:
    cli = importlib.import_module(CLI)
    monkeypatch.setattr(cli.metadata, "version", lambda _name: "0.0.2")
    declared(_store_holding(True))
    assert cli.sign_in_required() is False
    declared(_store_holding(False))
    assert cli.sign_in_required() is True
