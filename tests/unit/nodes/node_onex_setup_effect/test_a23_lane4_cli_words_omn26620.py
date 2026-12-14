# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23 item 24, this lane's part (AC136): onex CLI words.

Failure modes this catches: `onex dashboard --help` shows ticket ids, plan
names and node names and a developer option; `onex models add` prints the
install's tenant identity, names the provider by its id (openai_compatible),
and then says nothing for the whole of a slow check; `onex delegation on` with
no model sends a person to a tab of the onex TUI they are not in.
"""

from __future__ import annotations

import re
import time
from pathlib import Path

import pytest
from click.testing import CliRunner

from omnimarket.cli.cli_local import dashboard_command
from omnimarket.handlers import handler_model_keys as model_keys
from omnimarket.local_deployment import tenant_identity
from omnimarket.nodes.node_onex_setup_effect import cli_delegation

pytestmark = pytest.mark.unit

_INTERNAL = re.compile(r"OMN-\d+|plan T\d|node_[a-z_]+|``|projection|tenant")


def test_dashboard_help_is_short_customer_help_with_examples() -> None:
    said = CliRunner().invoke(dashboard_command, ["--help"]).output
    assert "Start, stop or open your onex dashboard." in said, said
    assert not _INTERNAL.search(said), _INTERNAL.search(said)
    assert "Examples:" in said, said
    assert "onex dashboard start" in said, said
    assert "--overlay" not in said, said
    assert "--help-all" in said, said


def test_dashboard_help_all_keeps_the_developer_option() -> None:
    said = CliRunner().invoke(dashboard_command, ["--help-all"]).output
    assert "--overlay" in said, said
    assert "Start, stop or open your onex dashboard." in said, said


def test_a_new_install_identity_is_not_printed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    made = tenant_identity.resolve_or_mint_local_deployment_tenant_id(
        None, db_path=tmp_path / "state.sqlite"
    )
    assert made
    said = capsys.readouterr()
    assert "tenant identity" not in said.err + said.out
    assert made not in said.err + said.out


def _check(monkeypatch: pytest.MonkeyPatch, seconds: float) -> list[str]:
    said: list[str] = []

    class _Found:
        model = "fake-m"

    def slow(*_args: object, **_kwargs: object) -> _Found:
        time.sleep(seconds)
        return _Found()

    monkeypatch.setattr(model_keys.endpoints, "key_backend", lambda *_: object())
    monkeypatch.setattr(model_keys, "discover_byok_model_sync", slow)
    # Amended 2026-12-06 (OMN-26620 Amendment 23, item 1): the check's refusal line
    # is key_check_refusal now (plain words for every outcome), so that is stubbed.
    monkeypatch.setattr(model_keys, "key_check_refusal", lambda *_a, **_k: None)
    monkeypatch.setattr(model_keys, "STILL_CHECKING_SECONDS", 0.1)
    model_keys.check_chosen_model("openai_compatible", None, "k", "fake-m", said.append)
    return said


def test_the_check_names_the_provider_by_its_label(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    said = _check(monkeypatch, 0)
    assert said[0] == "Checking that OpenAI-compatible lists fake-m for your key."
    assert not any("openai_compatible" in line for line in said), said


def test_a_slow_check_says_it_is_still_checking(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    said = _check(monkeypatch, 0.45)
    assert said.count("still checking…") >= 3, said
    assert said[-1].startswith("Model: fake-m"), said


def test_delegation_on_with_no_model_points_at_the_cli(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cli_delegation, "_has_runnable_model", lambda: False)
    result = CliRunner().invoke(cli_delegation.on_command, [])
    said = result.output
    assert result.exit_code == 1
    assert (
        "No model can run tasks yet. Add one with onex models add <provider>, or "
        # Amended 2026-12-06 (OMN-26620, operator ruling: /config and /model only): the command is /config or /model; /providers and /models are no longer commands.
        "run onex and open /config." in " ".join(said.split())
    ), said
    assert "tab" not in said.lower(), said


def test_delegation_on_with_an_unreadable_store_points_at_the_cli(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken() -> bool:
        raise OSError("disk")

    monkeypatch.setattr(cli_delegation, "_has_runnable_model", broken)
    said = CliRunner().invoke(cli_delegation.on_command, []).output
    assert "tab" not in said.lower(), said
    assert "onex models list" in said, said
