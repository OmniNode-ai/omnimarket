# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27629 AC8: `onex doctor` reports the environment, the sign-in, the cloud
gateway and whether a cloud key is saved.

Failures these catch: the rows not registered, so doctor never shows them; a
plain-onex run reporting dev (or a --dev run probing prod's gateway); a person who
only works locally shown a failure for having no account or key; a key saved for
dev reported as ready under plain onex; an unreadable store raising instead of
being said; a next step written as a terminal command instead of onex TUI words.
"""

from __future__ import annotations

from importlib.metadata import entry_points
from pathlib import Path

import pytest
from omnibase_core.enums.enum_health_status_value import EnumHealthStatusValue

from omnimarket.nodes.node_onex_setup_effect import doctor_check_cloud as rows
from omnimarket.nodes.node_onex_setup_effect.doctor_check_cloud import (
    CheckCloudGateway,
    CheckCloudKey,
    CheckOnexEnvironment,
    CheckOnexSignIn,
)

pytestmark = pytest.mark.unit

_PROD = "https://api.omninode.ai"
_DEV = "https://dev.api.omninode.ai"


@pytest.fixture
def probed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[str]:
    """An empty home on plain onex; the gateways asked are recorded."""
    for name in ("ONEX_ENV", "ONEX_ENVIRONMENTS_FILE", "ONEX_API_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    asked: list[str] = []

    def answers(gateway: str) -> bool:
        asked.append(gateway)
        return True

    monkeypatch.setattr(rows, "gateway_answers", answers)
    return asked


def _save_key(base_url: str) -> None:
    from omnibase_infra.gateway.client.store_gateway_credential import (
        StoreGatewayCredential,
    )

    StoreGatewayCredential(onex_home=Path.home() / ".onex").save_api_key(
        tenant_slug="acme", api_key="onxk_testkey", base_url=base_url
    )


def _all() -> dict[str, object]:
    return {
        check.check_name: check().run()
        for check in (
            CheckOnexEnvironment,
            CheckOnexSignIn,
            CheckCloudGateway,
            CheckCloudKey,
        )
    }


def test_doctor_checks_cloud_are_registered_for_onex_doctor() -> None:
    names = {ep.name for ep in entry_points(group="onex.doctor")}
    assert {"onex_environment", "onex_sign_in", "cloud_gateway", "cloud_key"} <= names


def test_doctor_checks_cloud_plain_onex_local_only_shows_no_failure(
    probed: list[str],
) -> None:
    """Amended 2026-12-24 (OMN-26620 AC222): someone who only works locally asks nothing
    of the cloud; before, its gateway was asked."""
    said = _all()
    assert said["onex environment"].message.startswith("prod")
    assert probed == []
    assert said["Cloud gateway"].status is EnumHealthStatusValue.UNKNOWN
    assert said["Cloud gateway"].message.startswith("Not asked")
    assert said["Sign-in"].message.startswith("Not signed in.")
    assert said["Cloud key"].message.startswith("Not set up.")
    assert all(r.status is not EnumHealthStatusValue.UNHEALTHY for r in said.values())


@pytest.mark.parametrize(
    ("env", "gateway"), [("dev", _DEV), ("staging", "https://staging.api.omninode.ai")]
)
def test_doctor_checks_cloud_a_flagged_run_reports_and_probes_its_own_environment(
    env: str, gateway: str, probed: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # Amended 2026-12-24 (OMN-26620 AC222): only someone who uses the cloud asks it.
    _save_key(gateway)
    monkeypatch.setenv("ONEX_ENV", env)
    said = _all()
    assert said["onex environment"].message.startswith(env)
    assert probed == [gateway]
    assert said["Cloud gateway"].status is EnumHealthStatusValue.HEALTHY
    assert gateway in said["Cloud gateway"].message


def test_doctor_checks_cloud_a_key_counts_only_in_its_own_environment(
    probed: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _save_key(_DEV)
    monkeypatch.setenv("ONEX_ENV", "dev")
    assert CheckCloudKey().run().status is EnumHealthStatusValue.HEALTHY
    monkeypatch.delenv("ONEX_ENV")
    on_prod = CheckCloudKey().run()
    assert on_prod.status is not EnumHealthStatusValue.HEALTHY
    assert "another environment" in on_prod.message


def test_doctor_checks_cloud_a_silent_gateway_fails_only_someone_set_up_for_it(
    probed: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rows, "gateway_answers", lambda _gateway: False)
    local_only = CheckCloudGateway().run()
    assert local_only.status is EnumHealthStatusValue.UNKNOWN
    # Amended 2026-12-24 (OMN-26620 AC222): it is not asked, so it is not judged.
    assert local_only.message.startswith("Not asked")
    with monkeypatch.context() as only_here:
        only_here.setattr(rows, "_view", lambda: {"signed_in": True})
        signed_in = CheckCloudGateway().run()
    assert signed_in.status is EnumHealthStatusValue.UNKNOWN
    assert "Not answering" in signed_in.message
    _save_key(_PROD)
    set_up = CheckCloudGateway().run()
    assert set_up.status is EnumHealthStatusValue.UNHEALTHY


def _sign_in_to(environment: str) -> None:
    from datetime import UTC, datetime, timedelta

    from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_environments import (
        load_sign_in_environments,
    )
    from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_session_store import (
        StoreSignInSession,
    )
    from omnimarket.nodes.node_onex_sign_in_effect.models.model_sign_in_session import (
        ModelSignInSession,
    )

    there = load_sign_in_environments()[1][environment]
    StoreSignInSession(onex_home=Path.home() / ".onex").save(
        ModelSignInSession(
            environment=environment,
            issuer=there.issuer,
            client_id=there.client_id,
            email="you@example.com",
            subject="s",
            token_endpoint=f"{there.issuer}/token",
            revocation_endpoint=f"{there.issuer}/revoke",
            access_token="a",
            refresh_token="r",
            access_expires_at=datetime.now(UTC) + timedelta(minutes=5),
        )
    )


@pytest.mark.parametrize("signed_in_to", ["dev", "staging", "prod"])
def test_doctor_checks_cloud_a_sign_in_names_the_account_in_its_own_environment_only(
    signed_in_to: str, probed: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A signed-in person sees their account; a sign-in saved for one environment is
    not shown on another (Amendment 13 A4: A4-1, A4-2)."""
    _sign_in_to(signed_in_to)
    for environment in ("dev", "staging", "prod"):
        monkeypatch.setenv("ONEX_ENV", environment)
        row = CheckOnexSignIn().run()
        if environment == signed_in_to:
            assert row.status is EnumHealthStatusValue.HEALTHY
            assert row.message == "Signed in as you@example.com."
        else:
            assert row.status is EnumHealthStatusValue.UNKNOWN
            assert row.message.startswith("Not signed in.")


def test_doctor_checks_cloud_an_unreadable_sign_in_is_said_not_raised(
    probed: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.nodes.node_onex_sign_in_effect import cli as sign_in_cli

    def broken(**_kwargs: object) -> dict[str, object]:
        raise RuntimeError("damaged config.yaml")

    monkeypatch.setattr(sign_in_cli, "settings_view", broken)
    for row in (CheckOnexEnvironment().run(), CheckOnexSignIn().run()):
        assert row.status is EnumHealthStatusValue.UNKNOWN
        assert "damaged" not in row.message


def test_doctor_checks_cloud_next_steps_are_onex_tui_words_not_commands(
    probed: list[str],
) -> None:
    for row in _all().values():
        assert "onex login" not in row.message
        assert " --" not in row.message
        assert "Run:" not in row.message
    assert "/login" in CheckOnexSignIn().run().message
    assert "/settings" in CheckCloudKey().run().message


@pytest.mark.parametrize(
    ("status", "healthy"), [(200, True), (302, False), (503, False), (None, False)]
)
def test_doctor_checks_cloud_health_request(
    monkeypatch: pytest.MonkeyPatch, status: int | None, healthy: bool
) -> None:
    import httpx

    requests = []

    def get(url: str, *, timeout: float, follow_redirects: bool) -> httpx.Response:
        requests.append((url, timeout, follow_redirects))
        if status is None:
            raise httpx.ReadTimeout("gateway did not answer")
        return httpx.Response(status)

    monkeypatch.setattr(httpx, "get", get)
    assert rows.gateway_answers(_DEV + "/") is healthy
    assert requests == [(_DEV + "/health", 8.0, False)]
