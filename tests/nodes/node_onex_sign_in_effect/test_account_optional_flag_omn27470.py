# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27470: a settings-store flag lets a beta user use onex locally with no OmniNode account.

Flag on: a clean home runs a local delegation through the launcher with no sign-in prompt and no request to the
identity provider, and the first-run sign-in screen is not required. Flag off: today's behaviour is unchanged.
"""

from __future__ import annotations

import importlib
from pathlib import Path

import httpx
import pytest
import yaml

from omnimarket.models.overlay_documents.model_onex_sign_in_overlay import (
    ModelOnexSignInOverlay,
)

pytestmark = pytest.mark.unit

LAUNCHER = "omnimarket.nodes.node_onex_sign_in_effect.launcher"
SETTINGS = "omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_settings"
CLI = "omnimarket.nodes.node_onex_sign_in_effect.cli"
LINE = "Sign in first: run onex login."
CONTRACT = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_onex_sign_in_effect/contract.yaml"
)


def _store_value(monkeypatch: pytest.MonkeyPatch, value: bool | None) -> None:
    """The settings store answers with ``value`` (None: it holds no record, the contract default stands)."""
    reader = importlib.import_module(
        "omnimarket.handlers.overlay_store.customer_path_settings"
    )
    real = reader.load_store_setting

    def fake(overlay_id: str, model: type, *args: object, **kw: object) -> object:
        assert overlay_id == "node_onex_sign_in_effect"
        assert "files" not in kw  # the customer-path read has no file source at all
        if value is None:
            return kw["default"]
        return ModelOnexSignInOverlay(account_optional_for_local_use=value)

    monkeypatch.setattr(reader, "load_store_setting", fake)
    assert real is not None


@pytest.fixture
def clean_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("ONEX_ENVIRONMENTS_FILE", raising=False)
    return tmp_path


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


@pytest.fixture
def gate_on(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The contract with the launcher gate on, the state in which a local command refuses with no sign-in."""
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


@pytest.mark.usefixtures("gate_on")
def test_flag_on_clean_home_runs_a_local_delegation_with_no_sign_in_and_no_identity_call(
    clean_home: Path,
    no_network: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _store_value(monkeypatch, True)
    code, shown, handed = _delegate(monkeypatch, capsys)
    assert code == 0, shown
    assert LINE not in shown
    assert handed == [["delegate", "task"]]
    assert no_network == []
    assert not (clean_home / ".onex" / "credentials.json").exists()


@pytest.mark.usefixtures("gate_on")
def test_flag_off_keeps_todays_refusal(
    clean_home: Path,
    no_network: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _store_value(monkeypatch, False)
    code, shown, handed = _delegate(monkeypatch, capsys)
    assert code != 0
    assert shown.strip() == LINE
    assert handed == []


def test_flag_on_first_run_screen_does_not_ask_for_an_account(
    clean_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cli = importlib.import_module(CLI)
    _store_value(monkeypatch, True)
    assert cli.sign_in_required() is False


@pytest.mark.parametrize("stored", [False, None])
def test_flag_off_or_unset_first_run_screen_still_asks(
    stored: bool | None, clean_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cli = importlib.import_module(CLI)
    _store_value(monkeypatch, stored)
    monkeypatch.setattr(
        cli.metadata, "version", lambda _name: "0.0.2"
    )  # a gated release
    assert cli.sign_in_required() is True


def test_flag_default_in_the_contract_is_off_and_a_store_failure_keeps_the_account_asked_for(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = importlib.import_module(SETTINGS)
    assert settings.read_sign_in_settings().account_optional_for_local_use is False
    reader = importlib.import_module("omnimarket.handlers.node_overlay_reader")

    def broken(*a: object, **k: object) -> object:
        raise RuntimeError("store down")

    monkeypatch.setattr(reader, "load_structured_overlay", broken)
    assert settings.account_optional_for_local_use() is False
