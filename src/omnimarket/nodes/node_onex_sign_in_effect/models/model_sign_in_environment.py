# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""ModelSignInEnvironment -- one environment a person can sign in to (OMN-25070 AC11).

Read from ``onex_environments.yaml`` shipped beside the commands, never written
in command code: the issuer, the public client, the dashboard and the gateway
differ per environment, and the rollout adds staging and prod to the file, not
to the code.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

__all__ = ["ModelSignInEnvironment"]


class ModelSignInEnvironment(BaseModel):
    """The sign-in issuer, client and addresses of one environment."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    name: str = Field(min_length=1)
    # The Keycloak realm URL. Tokens are accepted only when their ``iss`` is
    # exactly this value, so a token from another environment is refused.
    issuer: str = Field(min_length=1)
    # The public client the CLI signs in with (no secret ships in a CLI).
    client_id: str = Field(min_length=1)
    dashboard: str = Field(min_length=1)
    # Where the browser goes once the sign-in has finished: the dashboard's own
    # sign-in, which passes a browser already signed in at the issuer straight
    # through. Unset means the dashboard address itself.
    dashboard_sign_in: str | None = Field(default=None, min_length=1)
    gateway: str = Field(min_length=1)
    # Where a person makes a cloud key, as a line ends "paste one from ...": the
    # customer app's API Keys page (OMN-27629 C1). A person's own environments file
    # may name none, and the line then sends them to no address.
    key_page: str = Field(default="your OmniNode dashboard", min_length=1)
    # What a person is told the environment is (OMN-26620 AC55).
    label: str | None = Field(default=None, min_length=1)

    @property
    def display_name(self) -> str:
        """The service in plain words; the name when none are declared."""
        return self.label or self.name

    @property
    def explained_name(self) -> str:
        """The name a person types, with what it means beside it."""
        return f"{self.name} ({self.label})" if self.label else self.name
