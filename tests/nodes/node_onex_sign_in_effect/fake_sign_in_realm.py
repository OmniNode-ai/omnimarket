# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A fake Keycloak realm on an ``httpx.MockTransport`` for the sign-in unit tests (OMN-25070).

It signs real RS256 tokens with a key generated per test and publishes the
matching JWKS, so the code under test verifies signatures exactly as it does
against Keycloak. Each grant is counted, and each failure mode the tests need
(revoked refresh token, unreachable server, wrong issuer, denied or expired
code) is one attribute.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import threading
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

ISSUER = "https://sign-in.test/realms/omninode"
OTHER_ISSUER = "https://other-sign-in.test/realms/omninode"
CLIENT_ID = "onex-cli"
EMAIL = "person@example.test"


def _challenge_of(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode()).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


@dataclass
class FakeRealm:
    issuer: str = ISSUER
    token_issuer: str = ISSUER
    reachable: bool = True
    revoke_reachable: bool = True
    refresh_refused: bool = False
    device_answers: list[str] = field(
        default_factory=lambda: ["authorization_pending", "ok"]
    )
    expires_in: int = 300
    calls: dict[str, int] = field(default_factory=dict)
    issued: list[str] = field(default_factory=list)
    #: OMN-26044: the scope of each device request, and whether the realm allows an offline token.
    device_scopes: list[str] = field(default_factory=list)
    offline_allowed: bool = True
    offline_issued: set[str] = field(default_factory=set)
    _device_offline: bool = False
    answers: list[httpx.Response] = field(default_factory=list)
    _challenge: str = ""
    _device_challenge: str = ""
    _nonce: str = ""
    _serial: int = 0
    #: OMN-27629 AC15: Keycloak refuses a short (online) refresh token left unused past the SSO idle
    #: limit; an offline one has none. None keeps the old behaviour: no limit.
    idle_limit_seconds: int | None = None
    #: The realm's clock, which a test moves forward; when each refresh token was last used.
    clock: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))
    last_used: dict[str, datetime] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self._key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(self._key.public_key()))
        jwk.update({"kid": "test-key", "alg": "RS256", "use": "sig"})
        self._jwks = {"keys": [jwk]}

    # -- transport ---------------------------------------------------------

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self._handle))

    def _count(self, name: str) -> None:
        self.calls[name] = self.calls.get(name, 0) + 1

    def _handle(self, request: httpx.Request) -> httpx.Response:
        if not self.reachable:
            raise httpx.ConnectError("connection refused", request=request)
        path = request.url.path
        base = urllib.parse.urlsplit(self.issuer).path
        if path == f"{base}/.well-known/openid-configuration":
            return httpx.Response(200, json=self.discovery())
        if path == f"{base}/certs":
            return httpx.Response(200, json=self._jwks)
        form = dict(urllib.parse.parse_qsl(request.content.decode()))
        if path == f"{base}/protocol/openid-connect/token":
            return self._token(form)
        if path == f"{base}/protocol/openid-connect/auth/device":
            self._count("device_authorization")
            # As Keycloak does for a client set to PKCE S256: the device
            # request needs a challenge too (found by the E2E run 2026-11-27).
            if form.get("code_challenge_method") != "S256" or not form.get(
                "code_challenge"
            ):
                return httpx.Response(
                    400,
                    json={
                        "error": "invalid_request",
                        "error_description": "Missing parameter: code_challenge_method",
                    },
                )
            scope = form.get("scope", "")
            self.device_scopes.append(scope)
            self._device_offline = "offline_access" in scope.split()
            if self._device_offline and not self.offline_allowed:
                return httpx.Response(400, json={"error": "invalid_scope"})
            self._device_challenge = form["code_challenge"]
            return httpx.Response(
                200,
                json={
                    "device_code": "device-code-1",
                    "user_code": "ABCD-EFGH",
                    "verification_uri": f"{self.issuer}/device",
                    "verification_uri_complete": f"{self.issuer}/device?user_code=ABCD-EFGH",
                    "expires_in": 600,
                    "interval": 1,
                },
            )
        if path == f"{base}/protocol/openid-connect/revoke":
            if not self.revoke_reachable:
                raise httpx.ConnectError("network is unreachable", request=request)
            self._count("revoke")
            self.refresh_refused = True
            return httpx.Response(200)
        return httpx.Response(404)

    def discovery(self) -> dict[str, str]:
        realm = self.issuer
        return {
            "issuer": realm,
            "authorization_endpoint": f"{realm}/protocol/openid-connect/auth",
            "token_endpoint": f"{realm}/protocol/openid-connect/token",
            "device_authorization_endpoint": f"{realm}/protocol/openid-connect/auth/device",
            "revocation_endpoint": f"{realm}/protocol/openid-connect/revoke",
            "jwks_uri": f"{realm}/certs",
        }

    # -- grants ------------------------------------------------------------

    def _token(self, form: dict[str, str]) -> httpx.Response:
        grant = form.get("grant_type", "")
        self._count(grant)
        if grant == "authorization_code":
            challenge = _challenge_of(form.get("code_verifier", ""))
            if form.get("code") != "auth-code-1" or challenge != self._challenge:
                return httpx.Response(400, json={"error": "invalid_grant"})
            return httpx.Response(200, json=self._tokens(nonce=self._nonce))
        if grant == "refresh_token":
            if self.refresh_refused or form.get("refresh_token") not in self.issued:
                return httpx.Response(400, json={"error": "invalid_grant"})
            if self._idle_too_long(form.get("refresh_token", "")):
                return httpx.Response(400, json={"error": "invalid_grant"})
            return httpx.Response(
                200,
                json=self._grant_tokens(
                    offline=form.get("refresh_token") in self.offline_issued
                ),
            )
        if grant == "urn:ietf:params:oauth:grant-type:device_code":
            if _challenge_of(form.get("code_verifier", "")) != self._device_challenge:
                return httpx.Response(400, json={"error": "invalid_grant"})
            answer = self.device_answers.pop(0) if self.device_answers else "ok"
            if answer != "ok":
                return httpx.Response(400, json={"error": answer})
            return httpx.Response(
                200, json=self._grant_tokens(offline=self._device_offline)
            )
        return httpx.Response(400, json={"error": "unsupported_grant_type"})

    def _idle_too_long(self, refresh: str) -> bool:
        """Whether a short refresh token sat unused past the idle limit (an offline one never does)."""
        if self.idle_limit_seconds is None or refresh in self.offline_issued:
            return False
        idle = self.clock() - self.last_used.get(refresh, self.clock())
        return idle > timedelta(seconds=self.idle_limit_seconds)

    def _grant_tokens(self, *, offline: bool) -> dict[str, object]:
        """Tokens for a refresh or device grant; the offline marker is passed only when it is set."""
        if offline:
            return self._tokens(nonce=None, offline=True)
        return self._tokens(nonce=None)

    def _tokens(self, *, nonce: str | None, offline: bool = False) -> dict[str, object]:
        self._serial += 1
        now = datetime.now(UTC)
        base = {
            "iat": now,
            "exp": now + timedelta(seconds=self.expires_in),
            "sub": "person-1",
        }
        access = jwt.encode(
            {**base, "iss": self.token_issuer, "azp": CLIENT_ID, "n": self._serial},
            self._key,
            algorithm="RS256",
            headers={"kid": "test-key"},
        )
        refresh = f"refresh-token-{self._serial}"
        self.issued.append(refresh)
        self.last_used[refresh] = self.clock()
        if offline:
            self.offline_issued.add(refresh)
        id_claims = {**base, "iss": self.token_issuer, "aud": CLIENT_ID, "email": EMAIL}
        if nonce:
            id_claims["nonce"] = nonce
        id_token = jwt.encode(
            id_claims, self._key, algorithm="RS256", headers={"kid": "test-key"}
        )
        return {
            "access_token": access,
            "refresh_token": refresh,
            "id_token": id_token,
            "expires_in": self.expires_in,
            # As Keycloak answers: an offline token's lifetime is 0.
            "refresh_expires_in": 0 if offline else 1800,
            "token_type": "Bearer",
        }

    # -- the browser -------------------------------------------------------

    def browser(
        self,
        *,
        error: str | None = None,
        state: str | None = None,
        code: str = "auth-code-1",
        blocks: bool = False,
    ) -> tuple[list[str], object]:
        """An opener that plays the person's browser: it returns to the callback.

        Returns the list the opened URLs are appended to, and the opener.
        """
        opened: list[str] = []

        def open_browser(url: str) -> bool:
            opened.append(url)
            query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
            self._challenge = query.get("code_challenge", "")
            self._nonce = query.get("nonce", "")
            answer = {"state": state if state is not None else query["state"]}
            answer.update({"error": error} if error else {"code": code})
            callback = f"{query['redirect_uri']}?{urllib.parse.urlencode(answer)}"

            def visit() -> None:
                with contextlib.suppress(httpx.HTTPError):
                    self.answers.append(httpx.get(callback, timeout=5))

            if blocks:
                visit()
                return True
            threading.Thread(target=visit, daemon=True).start()
            return True

        return opened, open_browser
