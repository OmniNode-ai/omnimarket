# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A computer with onex on it, for the tests of the key sync (OMN-28737): a temporary home, a real
sign-in and cloud key, keys in the real local store, and one stand-in cloud for each environment."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import click
import pytest
from click.testing import CliRunner, Result
from pydantic import SecretStr

from omnimarket.inference.local_byok_credential_adapter import (
    local_model_tests_path,
    register_local_byok_credential,
)
from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_environments import (
    load_sign_in_environments,
)
from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_session_store import (
    StoreSignInSession,
)
from omnimarket.nodes.node_onex_sign_in_effect.models.model_sign_in_session import (
    ModelSignInSession,
)
from tests.nodes.node_cloud_provider_sync_effect.test_golden_chain_cloud_provider_sync_effect import (
    Onex,
    onex,
)

__all__ = ["PLANTED", "Computer", "computer", "onex"]

#: A made-up key. No output, log or file of a test may show it.
PLANTED = "planted-provider-key-7f3a91"


class Computer:
    """Runs ``onex models ...`` as typed, and says what each cloud heard."""

    def __init__(self, onex: Onex, monkeypatch: pytest.MonkeyPatch) -> None:
        self.onex = onex
        self.clouds = onex.clouds
        self.dev = onex.clouds["dev"]
        self._monkeypatch = monkeypatch
        self.use("dev")
        for name in self.clouds:
            self.sign_in(name)

    def use(self, environment: str) -> None:
        """What ``onex --dev``, ``--staging`` or plain ``onex`` records for a run."""
        self._monkeypatch.setenv("ONEX_ENV", environment)

    @property
    def _sessions(self) -> StoreSignInSession:
        return StoreSignInSession(onex_home=self.onex.home / ".onex")

    def sign_in(self, environment: str) -> None:
        env = load_sign_in_environments()[1][environment]
        self._sessions.save(
            ModelSignInSession(
                environment=environment,
                issuer=env.issuer,
                client_id=env.client_id,
                email="you@example.com",
                subject="s",
                token_endpoint=f"{env.issuer}/token",
                revocation_endpoint=f"{env.issuer}/revoke",
                access_token=SecretStr("a"),
                refresh_token=SecretStr("r"),
                access_expires_at=datetime.now(UTC) + timedelta(minutes=5),
            )
        )

    def sign_out(self, environment: str = "dev") -> None:
        self._sessions.clear(environment)

    def keep_key(
        self,
        provider: str,
        *models: str,
        key: str = PLANTED,
        test: str | None = "passed",
        **more: Any,
    ) -> None:
        """A key and, unless ``test`` is None, how its last test ended."""
        register_local_byok_credential(provider, key, models=models or None, **more)
        if test is not None:
            self.record_test(provider, test)

    def record_test(
        self, provider: str, status: str, when: datetime | None = None
    ) -> None:
        """As ``onex models test`` records it."""
        path = local_model_tests_path()
        kept = json.loads(path.read_text("utf-8")) if path.is_file() else {}
        moment = (when or datetime.now(UTC)).isoformat(timespec="seconds")
        kept[provider] = {"provider": provider, "status": status, "tested_at": moment}
        path.write_text(json.dumps(kept), encoding="utf-8")

    def terminal(self, there: bool = True) -> None:
        """Whether a person sits at the terminal; typed text is piped in either way."""
        self._monkeypatch.setattr(
            "omnimarket.nodes.node_cloud_provider_sync_effect.handlers.handler_cloud_provider_sync._terminal",
            lambda: there,
        )

    def models(self, *args: str, typed: str | None = None) -> Result:
        from omnimarket.nodes.node_model_setup_effect.cli_model_group import (
            models_group,
        )

        assert isinstance(models_group, click.Group)
        return CliRunner().invoke(models_group, list(args), input=typed)

    def sent(self) -> dict[str, int]:
        """The writes each cloud heard."""
        return {
            name: len([one for one in cloud.heard if one.method != "GET"])
            for name, cloud in self.clouds.items()
        }

    def heard(self) -> dict[str, int]:
        return self.onex.requests()


@pytest.fixture
def computer(onex: Onex, monkeypatch: pytest.MonkeyPatch) -> Computer:
    # The last test of each key is recorded beside the setup effect's own store path.
    store: Path = onex.home / "delegation.sqlite"
    monkeypatch.setattr(
        "omnimarket.nodes.node_model_setup_effect.handlers.handler_model_setup.default_evidence_db_path",
        lambda: store,
    )
    monkeypatch.setenv("ONEX_STATE_DIR", str(onex.home / "state"))
    return Computer(onex, monkeypatch)
