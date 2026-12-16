# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27629 E17 (YES OMN27629-CLOUD-SIGNIN-EDGES): `onex cloud delegate` with the
saved key needs the onex sign-in for that environment, as the onex TUI does.

Failures these catch: a saved key sending a task for a signed-out person; the
refusal not naming the environment or the sign-in command; a sign-in for another
environment counting; the team's explicit --api-key-file/--base-url path refused.
The command's real wiring runs; only the HTTP client is substituted.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import CliRunner

from omnimarket.cli.cli_cloud import cloud_group
from tests.unit.cli.test_cli_cloud import _BASE_URL, _KEY, _factory
from tests.unit.nodes.node_onex_setup_effect.test_tui_cloud_sign_in_omn27629 import (
    _sign_in,
)

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _dev(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("ONEX_ENV", "dev")
    for name in ("ONEX_API_BASE_URL", "ONEX_API_KEY_FILE", "ONEX_ENVIRONMENTS_FILE"):
        monkeypatch.delenv(name, raising=False)


def _saved_key(tmp_path: Path) -> None:
    from omnibase_infra.gateway.client.store_gateway_credential import (
        StoreGatewayCredential,
    )

    StoreGatewayCredential(onex_home=tmp_path / ".onex").save_api_key(
        tenant_slug="team", api_key=_KEY, base_url=_BASE_URL
    )


def _delegate(tmp_path: Path, *extra: str) -> tuple[object, list[object]]:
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
            *extra,
        ],
        obj={"transport_factory": factory},
    )
    return result, made


def test_e17_a_saved_key_without_the_sign_in_sends_nothing(tmp_path: Path) -> None:
    _saved_key(tmp_path)
    result, made = _delegate(tmp_path)
    assert result.exit_code != 0  # type: ignore[attr-defined]
    out = result.output  # type: ignore[attr-defined]
    assert "Cloud work needs you to sign in to DEV first: run" in out, out
    assert "run onex --dev login" in out, out
    assert not made


def test_e17_a_sign_in_for_prod_does_not_count_on_dev(tmp_path: Path) -> None:
    _saved_key(tmp_path)
    _sign_in(tmp_path, "prod")
    result, made = _delegate(tmp_path)
    assert result.exit_code != 0  # type: ignore[attr-defined]
    assert "sign in to DEV first" in result.output  # type: ignore[attr-defined]
    assert not made


def test_e17_signed_in_with_a_saved_key_sends_the_task(tmp_path: Path) -> None:
    _saved_key(tmp_path)
    _sign_in(tmp_path)
    result, made = _delegate(tmp_path)
    assert result.exit_code == 0, result.output  # type: ignore[attr-defined]
    assert len(made) == 1


def test_e17_explicit_key_and_gateway_flags_need_no_sign_in(tmp_path: Path) -> None:
    key_file = tmp_path / "key"
    key_file.write_text(_KEY)
    key_file.chmod(0o600)  # the onex CLI refuses a key others can read
    result, made = _delegate(
        tmp_path, "--api-key-file", str(key_file), "--base-url", _BASE_URL
    )
    assert result.exit_code == 0, result.output  # type: ignore[attr-defined]
    assert len(made) == 1
