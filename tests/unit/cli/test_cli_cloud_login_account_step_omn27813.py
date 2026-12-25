# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27813 AC1: `onex cloud login` says at once what cloud work still needs.

Recorded walk (released 0.0.8, plain onex): `onex cloud login --api-key-stdin`
accepted the key, and the next command, `onex cloud delegate`, refused because no
account sign-in existed. Login had said nothing about it.

Failures these catch: a key saved with no word about the account sign-in; a
command in the login line that differs from the one the refusal names; the line
shown to a signed-in person or for a self-hosted gateway, where nothing is
missing; help text that names the key and not the sign-in. The command's real
wiring runs; the tenant slug is given so no gateway is called.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import CliRunner, Result

from omnimarket.cli.cli_cloud import cloud_group
from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_environments import (
    load_sign_in_environments,
)
from tests.unit.cli.test_cli_cloud import _KEY, _factory
from tests.unit.nodes.node_onex_setup_effect.test_tui_cloud_sign_in_omn27629 import (
    _sign_in,
)

pytestmark = pytest.mark.unit

_MISSING = "also needs your"


@pytest.fixture(autouse=True)
def _clean_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    for name in (
        "ONEX_ENV",
        "ONEX_API_KEY",
        "ONEX_API_BASE_URL",
        "ONEX_API_KEY_FILE",
        "ONEX_ENVIRONMENTS_FILE",
    ):
        monkeypatch.delenv(name, raising=False)


def _gateway(environment: str) -> str:
    return str(load_sign_in_environments()[1][environment].gateway)


def _login(*extra: str) -> Result:
    return CliRunner().invoke(
        cloud_group,
        ["login", "--api-key-stdin", "--tenant-slug", "team", *extra],
        input=_KEY,
    )


def _delegate(tmp_path: Path) -> tuple[Result, list[object]]:
    factory, made = _factory()
    result = CliRunner().invoke(
        cloud_group,
        [
            "delegate",
            "Summarize this.",
            "--task-type",
            "summarization",
            "--output-dir",
            str(tmp_path / "runs"),
        ],
        obj={"transport_factory": factory},
    )
    return result, made


def test_login_on_prod_names_the_account_sign_in_still_needed() -> None:
    result = _login()
    assert result.exit_code == 0, result.output
    assert (
        "Not ready for cloud work yet: onex cloud delegate also needs your "
        "OmniNode account sign-in. Run: onex login\n"
    ) in result.output, result.output


def test_login_and_the_refusal_name_the_same_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ONEX_ENV", "dev")
    saved = _login()
    assert saved.exit_code == 0, saved.output
    assert "Run: onex --dev login" in saved.output, saved.output
    refused, made = _delegate(tmp_path)
    assert refused.exit_code != 0
    assert "run onex --dev login" in refused.output, refused.output
    assert not made


def test_login_for_another_of_our_gateways_names_that_environment() -> None:
    result = _login("--base-url", _gateway("dev"))
    assert result.exit_code == 0, result.output
    assert "onex --dev cloud delegate also needs your DEV account" in result.output
    assert "Run: onex --dev login" in result.output, result.output


def test_login_when_signed_in_says_nothing_is_missing(tmp_path: Path) -> None:
    _sign_in(tmp_path, "prod")
    result = _login()
    assert result.exit_code == 0, result.output
    assert _MISSING not in result.output, result.output


def test_login_for_a_self_hosted_gateway_says_nothing_is_missing() -> None:
    result = _login("--base-url", "https://gateway.example.test")
    assert result.exit_code == 0, result.output
    assert _MISSING not in result.output, result.output


@pytest.mark.parametrize("command", [[], ["login"], ["delegate"]])
def test_help_names_the_account_sign_in(command: list[str]) -> None:
    result = CliRunner().invoke(cloud_group, [*command, "--help"])
    assert result.exit_code == 0, result.output
    flat = " ".join(result.output.split())
    assert "account sign-in" in flat, result.output
    assert "onex login" in flat, result.output
