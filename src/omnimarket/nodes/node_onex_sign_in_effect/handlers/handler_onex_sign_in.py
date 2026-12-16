# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerOnexSignIn -- a person signs in to an environment's Keycloak (OMN-25070 AC8 to AC10).

Two ways in, one result:

* **Browser.** An authorization-code flow with PKCE (S256) whose redirect is a
  loopback address the operating system picks a free port for
  (``http://127.0.0.1:<port>/callback``, RFC 8252). The callback must carry the
  ``state`` this request made; any other value is refused and nothing is kept.
* **Code.** The device authorization grant (RFC 8628), for ssh sessions and
  machines with no browser: the person types a short code on a web page and the
  CLI polls until they approve, deny, or the code expires.

Every token is checked against the environment before it is kept: the ID
token's signature against the realm's published keys, and its ``iss`` and the
access token's ``iss`` against the environment's issuer, so a token from another
environment's realm is refused. Refresh and revocation use the endpoints the
realm advertises. Every failure is a ``ModelOnexError`` whose message says what
happened in plain words; no token value is ever part of one.

``SignInTokenFile`` keeps the two token values in ``~/.onex/credentials.json``
beside the machine credential of ``onex auth login``, with the same 0600
pattern as omnibase_infra's ``StoreGatewayCredential``: the file is created at
0600 and tightened before any value is written, and a group- or
world-readable file is refused on every read.
"""

from __future__ import annotations

import base64
import hashlib
import http.server
import json
import secrets
import stat
import threading
import time
import urllib.parse
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final, override

import httpx
import jwt
from omnibase_core.enums.enum_core_error_code import EnumCoreErrorCode
from omnibase_core.errors.model_onex_error import ModelOnexError
from pydantic import SecretStr

from omnimarket.nodes.node_onex_sign_in_effect.handlers.environment_choice import (
    sign_in_command,
)
from omnimarket.nodes.node_onex_sign_in_effect.models.model_sign_in_environment import (
    ModelSignInEnvironment,
)
from omnimarket.nodes.node_onex_sign_in_effect.models.model_sign_in_session import (
    ModelSignInSession,
)

__all__ = ["DeviceSignIn", "HandlerOnexSignIn", "SignInTokenFile"]

_SCOPE: Final[str] = "openid email profile"
_CALLBACK_PATH: Final[str] = "/callback"
_DEVICE_GRANT: Final[str] = "urn:ietf:params:oauth:grant-type:device_code"
# A token this close to expiry is refreshed before use rather than sent.
_EXPIRY_SKEW: Final[timedelta] = timedelta(seconds=30)


def _sign_in_again(environment: str) -> str:
    return f"Run {sign_in_command(environment)} to sign in again."


_PAGE_REFUSED: Final[bytes] = (
    b"<!doctype html><title>onex</title><p>This sign-in was not completed. "
    b"Return to your terminal.</p>"
)


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _fail(message: str, code: EnumCoreErrorCode) -> ModelOnexError:
    return ModelOnexError(message, error_code=code)


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


_HTTP_TIMEOUT_SECONDS: Final[float] = 10.0


def open_sign_in_client() -> httpx.Client:
    """The HTTP client the sign-in requests use: short timeout, no redirects."""
    return httpx.Client(timeout=_HTTP_TIMEOUT_SECONDS, follow_redirects=False)


def loopback_redirect(server: http.server.HTTPServer) -> str:
    """The address the browser returns to: where ``server`` listens (RFC 8252)."""
    host, port = server.server_address[:2]
    return urllib.parse.urlunsplit(("http", f"{host!s}:{port}", _CALLBACK_PATH, "", ""))


@dataclass(frozen=True)
class DeviceSignIn:
    """What the person needs to approve a code sign-in, plus what the poll needs."""

    user_code: str
    verification_uri: str
    verification_uri_complete: str
    device_code: str
    interval: int
    expires_at: datetime
    #: The PKCE verifier for the poll: Keycloak asks a client set to S256 for a
    #: challenge on the device request too.
    code_verifier: str = field(default="", repr=False)


@dataclass
class _Callback:
    #: Checks the callback and finishes the sign-in, before the browser is answered.
    complete: Callable[[dict[str, str]], ModelSignInSession]
    #: Where a browser whose sign-in finished goes next.
    landing: str
    #: The state this sign-in sent; a request without it is not its answer.
    state: str
    taken: bool = False
    #: Whether a request with another state came.
    strayed: bool = False
    session: ModelSignInSession | None = None
    error: ModelOnexError | None = None
    arrived: threading.Event = field(default_factory=threading.Event)


class _LoopbackServer(http.server.HTTPServer):
    """Answers the one browser callback and records its query parameters."""

    callback: _Callback

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _CallbackHandler)

    @property
    def port(self) -> int:
        return int(self.server_address[1])


class _CallbackHandler(http.server.BaseHTTPRequestHandler):
    server: _LoopbackServer

    def do_GET(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path != _CALLBACK_PATH:
            self.send_response(404)
            self.end_headers()
            return
        params = dict(urllib.parse.parse_qsl(parsed.query))
        callback = self.server.callback
        sent = params.get("state", "").encode()
        if not secrets.compare_digest(sent, callback.state.encode()):
            # Any local program can ask here: refused, and the real answer awaited.
            callback.strayed = True
            self._refuse()
            return
        if callback.taken:
            # Only the first callback counts; a repeat never reaches the dashboard.
            self._refuse()
            return
        callback.taken = True
        try:
            # Finished here, on the server's thread, so the browser is sent to
            # the dashboard only once there is a session, and an opener that
            # blocks until the page is done cannot deadlock the exchange.
            try:
                callback.session = callback.complete(params)
            except ModelOnexError as exc:
                callback.error = exc
            if callback.session is None:
                self._refuse()
                return
            self.send_response(303)
            self.send_header("Location", callback.landing)
            # The callback address carries the authorization code.
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", "0")
            self.end_headers()
        finally:
            callback.arrived.set()

    def _refuse(self) -> None:
        self.send_response(400)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(_PAGE_REFUSED)

    @override
    def log_message(self, format: str, *args: Any) -> None:
        # The request line carries the authorization code; never log it.
        _ = (format, args)


#: Failed checks in a row before a code sign-in gives up on the server.
_AWAY_LIMIT: Final[int] = 12


class HandlerOnexSignIn:
    """Sign in, refresh and sign out against one environment's realm."""

    def __init__(
        self,
        *,
        environment: ModelSignInEnvironment,
        http: httpx.Client,
        clock: Callable[[], datetime] = _utcnow,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        self._environment = environment
        self._http = http
        self._clock = clock
        self._sleep = sleep or time.sleep
        self._discovery: dict[str, object] | None = None

    # -- the realm ---------------------------------------------------------

    def _unreachable(self, exc: Exception) -> ModelOnexError:
        return _fail(
            f"cannot reach the sign-in server for {self._environment.display_name} "
            f"({self._environment.issuer}): {type(exc).__name__}.",
            EnumCoreErrorCode.NETWORK_ERROR,
        )

    def _endpoint(self, name: str) -> str:
        if self._discovery is None:
            url = f"{self._environment.issuer}/.well-known/openid-configuration"
            try:
                response = self._http.get(url)
            except httpx.HTTPError as exc:
                raise self._unreachable(exc) from exc
            if response.status_code != 200:
                raise _fail(
                    f"the sign-in server for {self._environment.display_name} answered "
                    f"HTTP {response.status_code} at {url}.",
                    EnumCoreErrorCode.SERVICE_UNAVAILABLE,
                )
            document = self._body(response)
            if document.get("issuer") != self._environment.issuer:
                raise _fail(
                    f"the sign-in server at {self._environment.issuer} names a "
                    f"different issuer ({document.get('issuer')!r}); refusing it.",
                    EnumCoreErrorCode.AUTHENTICATION_ERROR,
                )
            self._discovery = document
        value = self._discovery.get(name)
        if not isinstance(value, str) or not value:
            raise _fail(
                f"the sign-in server for {self._environment.display_name} does not "
                f"offer {name}.",
                EnumCoreErrorCode.SERVICE_UNAVAILABLE,
            )
        return value

    def _post(self, endpoint: str, data: dict[str, str]) -> httpx.Response:
        try:
            return self._http.post(self._endpoint(endpoint), data=data)
        except httpx.HTTPError as exc:
            raise self._unreachable(exc) from exc

    def _body(self, response: httpx.Response) -> dict[str, object]:
        """The reply's JSON object; a page that is not the server's is refused."""
        try:
            body = response.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise self._not_the_server()
        return body

    def _not_the_server(self) -> ModelOnexError:
        return _fail(
            f"the sign-in server for {self._environment.display_name} did not answer "
            "as a sign-in server; check the network (a Wi-Fi sign-in page or a "
            "proxy can answer instead).",
            EnumCoreErrorCode.SERVICE_UNAVAILABLE,
        )

    # -- browser sign-in ---------------------------------------------------

    def sign_in_with_browser(
        self,
        *,
        open_browser: Callable[[str], bool],
        timeout_seconds: float,
        server_factory: Callable[[], _LoopbackServer] = _LoopbackServer,
    ) -> ModelSignInSession | None:
        """Run the browser sign-in; None when no browser could be opened.

        None (rather than an error) lets the caller fall back to the code sign-in
        with nothing half-done: the loopback server is closed and nothing is kept.
        """
        authorization_endpoint = self._endpoint("authorization_endpoint")
        try:
            server = server_factory()
        except OSError:
            return None
        verifier = secrets.token_urlsafe(64)
        state = secrets.token_urlsafe(32)
        nonce = secrets.token_urlsafe(32)
        redirect_uri = loopback_redirect(server)

        def complete(params: dict[str, str]) -> ModelSignInSession:
            if "error" in params:
                raise _fail(
                    "the sign-in was cancelled in the browser "
                    f"({_one_line(params['error'])}); nothing was stored.",
                    EnumCoreErrorCode.AUTHENTICATION_ERROR,
                )
            response = self._post(
                "token_endpoint",
                {
                    "grant_type": "authorization_code",
                    "code": params.get("code", ""),
                    "redirect_uri": redirect_uri,
                    "client_id": self._environment.client_id,
                    "code_verifier": verifier,
                },
            )
            return self._session_from(response, nonce=nonce)

        server.callback = _Callback(
            complete=complete,
            landing=self._environment.dashboard_sign_in or self._environment.dashboard,
            state=state,
        )
        # Served on its own thread from before the browser opens, so an opener
        # that blocks until the page is done cannot deadlock the callback.
        serving = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True
        )
        serving.start()
        try:
            query = urllib.parse.urlencode(
                {
                    "response_type": "code",
                    "client_id": self._environment.client_id,
                    "redirect_uri": redirect_uri,
                    "scope": _SCOPE,
                    "state": state,
                    "nonce": nonce,
                    "code_challenge": _b64url(
                        hashlib.sha256(verifier.encode("ascii")).digest()
                    ),
                    "code_challenge_method": "S256",
                }
            )
            try:
                opened = open_browser(f"{authorization_endpoint}?{query}")
            except Exception:  # any opener failure means "no browser"
                opened = False
            if not opened:
                return None
            arrived = server.callback.arrived.wait(timeout_seconds)
            if not arrived and server.callback.strayed:
                raise _fail(
                    "the browser returned a sign-in that this request did not start "
                    "(the state value did not match); it was refused and nothing "
                    "was stored.",
                    EnumCoreErrorCode.AUTHENTICATION_ERROR,
                )
            if not arrived:
                raise _fail(
                    f"timed out after {int(timeout_seconds)} seconds waiting "
                    "for the browser sign-in; nothing was stored.",
                    EnumCoreErrorCode.TIMEOUT_EXCEEDED,
                )
        finally:
            server.shutdown()
            server.server_close()

        if server.callback.error is not None:
            raise server.callback.error
        if server.callback.session is None:
            raise _fail(
                "the browser sign-in stopped before it finished; nothing was stored.",
                EnumCoreErrorCode.AUTHENTICATION_ERROR,
            )
        return server.callback.session

    # -- code sign-in ------------------------------------------------------

    def start_device_sign_in(self, *, extra_scope: str | None = None) -> DeviceSignIn:
        """Start a code sign-in; ``extra_scope`` (the contract's long-lived token scope, OMN-26044) is added."""
        verifier = secrets.token_urlsafe(64)
        response = self._post(
            "device_authorization_endpoint",
            {
                "client_id": self._environment.client_id,
                "scope": f"{_SCOPE} {extra_scope}" if extra_scope else _SCOPE,
                "code_challenge": _b64url(
                    hashlib.sha256(verifier.encode("ascii")).digest()
                ),
                "code_challenge_method": "S256",
            },
        )
        if response.status_code != 200:
            raise _fail(
                f"the sign-in server for {self._environment.display_name} refused a code "
                f"sign-in (HTTP {response.status_code}).",
                EnumCoreErrorCode.AUTHENTICATION_ERROR,
            )
        body = self._body(response)
        try:
            return self._device_from(body, verifier)
        except (KeyError, OverflowError, TypeError, ValueError) as exc:
            raise _fail(
                f"the sign-in server for {self._environment.display_name} sent no usable code.",
                EnumCoreErrorCode.SERVICE_UNAVAILABLE,
            ) from exc

    def _device_from(self, body: dict[str, object], verifier: str) -> DeviceSignIn:
        return DeviceSignIn(
            user_code=_one_line(body["user_code"]) or "",
            verification_uri=_web_address(body["verification_uri"]),
            verification_uri_complete=_web_address(
                body.get("verification_uri_complete") or body["verification_uri"]
            ),
            device_code=str(body["device_code"]),
            interval=max(1, min(60, int(str(body.get("interval") or 5)))),
            expires_at=self._clock() + timedelta(seconds=int(str(body["expires_in"]))),
            code_verifier=verifier,
        )

    def finish_device_sign_in(self, device: DeviceSignIn) -> ModelSignInSession:
        interval = device.interval
        away = 0
        while True:
            if self._clock() >= device.expires_at:
                raise _fail(
                    "the code expired before it was approved; nothing was stored.",
                    EnumCoreErrorCode.TIMEOUT_EXCEEDED,
                )
            try:
                response = self._post(
                    "token_endpoint",
                    {
                        "grant_type": _DEVICE_GRANT,
                        "device_code": device.device_code,
                        "client_id": self._environment.client_id,
                        "code_verifier": device.code_verifier,
                    },
                )
                self._refuse_outage(response)
            except ModelOnexError:
                # The person is on the code page: a short outage does not end it.
                away += 1
                if away > _AWAY_LIMIT:
                    raise
                self._sleep(interval)
                continue
            away = 0
            if response.status_code == 200:
                return self._session_from(response, nonce=None)
            error = _error_of(response)
            if error == "authorization_pending":
                self._sleep(interval)
                continue
            if error == "slow_down":
                interval += 5
                self._sleep(interval)
                continue
            if error == "access_denied":
                raise _fail(
                    "the sign-in was denied on the code page; nothing was stored.",
                    EnumCoreErrorCode.AUTHENTICATION_ERROR,
                )
            if error == "expired_token":
                raise _fail(
                    "the code expired before it was approved; nothing was stored.",
                    EnumCoreErrorCode.TIMEOUT_EXCEEDED,
                )
            raise _fail(
                f"the code sign-in failed ({error or response.status_code}); "
                "nothing was stored.",
                EnumCoreErrorCode.AUTHENTICATION_ERROR,
            )

    # -- an existing session -----------------------------------------------

    def fresh(self, session: ModelSignInSession) -> ModelSignInSession:
        """The session itself while its access token is good, else a refreshed one."""
        if session.issuer != self._environment.issuer:
            raise _fail(
                f"the stored sign-in was issued by {session.issuer}, not by "
                f"{self._environment.display_name}'s {self._environment.issuer}. "
                f"{_sign_in_again(self._environment.name)}",
                EnumCoreErrorCode.AUTHENTICATION_ERROR,
            )
        if self._clock() + _EXPIRY_SKEW < session.access_expires_at:
            return session
        return self.refresh(session)

    def refresh(self, session: ModelSignInSession) -> ModelSignInSession:
        response = self._post(
            "token_endpoint",
            {
                "grant_type": "refresh_token",
                "refresh_token": session.refresh_token.get_secret_value(),
                "client_id": self._environment.client_id,
            },
        )
        self._refuse_outage(response)
        if response.status_code != 200 and _error_of(response) != "invalid_grant":
            # Not the realm refusing this sign-in (a proxy, a portal): keep it.
            raise _fail(
                f"the sign-in server for {self._environment.display_name} answered HTTP "
                f"{response.status_code}; your sign-in was kept. "
                "Try again in a moment; if it lasts, run onex logout and sign in again.",
                EnumCoreErrorCode.SERVICE_UNAVAILABLE,
            )
        if response.status_code != 200:
            raise _fail(
                f"your sign-in to {self._environment.display_name} has expired or was "
                f"revoked. {_sign_in_again(self._environment.name)}",
                EnumCoreErrorCode.AUTHENTICATION_ERROR,
            )
        return self._session_from(response, nonce=None, previous=session)

    def revoke(self, session: ModelSignInSession) -> None:
        """Revoke the refresh token at the realm; raises when that is not confirmed."""
        # The realm's own address, never the stored one: the entry is in a plain
        # file, and the token must not go where an edited entry points.
        endpoint = self._endpoint("revocation_endpoint")
        try:
            response = self._http.post(
                endpoint,
                data={
                    "token": session.refresh_token.get_secret_value(),
                    "token_type_hint": "refresh_token",
                    "client_id": session.client_id,
                },
            )
        except httpx.HTTPError as exc:
            raise self._unreachable(exc) from exc
        if response.status_code != 200:
            raise _fail(
                f"the sign-in server answered HTTP {response.status_code} to the "
                "sign-out.",
                EnumCoreErrorCode.SERVICE_UNAVAILABLE,
            )

    def _refuse_outage(
        self, response: httpx.Response, *, any_error: bool = False
    ) -> None:
        """Say an outage as one: it is never a refusal, so nothing is removed.

        The token endpoint refuses with a 4xx; a page of public keys has no
        refusal to give, so there any error status is an outage.
        """
        status = response.status_code
        if status >= 500 or status in (408, 429) or (any_error and status != 200):
            raise _fail(
                f"the sign-in server for {self._environment.display_name} answered HTTP "
                f"{status}; try again in a moment.",
                EnumCoreErrorCode.SERVICE_UNAVAILABLE,
            )

    # -- tokens ------------------------------------------------------------

    def _session_from(
        self,
        response: httpx.Response,
        *,
        nonce: str | None,
        previous: ModelSignInSession | None = None,
    ) -> ModelSignInSession:
        if response.status_code != 200:
            raise _fail(
                f"the sign-in server refused the sign-in "
                f"({_error_of(response) or response.status_code}); nothing was stored.",
                EnumCoreErrorCode.AUTHENTICATION_ERROR,
            )
        body = self._body(response)
        access = str(body.get("access_token") or "")
        refresh = str(body.get("refresh_token") or "")
        # The realm marks an offline (long-lived) refresh token with a lifetime of 0 (OMN-26044).
        long_lived = body.get("refresh_expires_in") == 0 or (
            previous is not None and previous.long_lived
        )
        if not refresh and previous is not None:
            # A refresh can leave the existing refresh token in force.
            refresh = previous.refresh_token.get_secret_value()
        if not access or not refresh:
            raise _fail(
                "the sign-in server returned no access or refresh token; "
                "nothing was stored.",
                EnumCoreErrorCode.AUTHENTICATION_ERROR,
            )
        subject = self._require_issuer(access, what="access token")
        id_token = body.get("id_token")
        if id_token:
            claims = self._verified_id_claims(str(id_token), nonce=nonce)
        elif previous is not None:
            claims = {
                "email": previous.email,
                "sub": previous.subject,
                "name": previous.name,
            }
        else:
            raise _fail(
                "the sign-in server returned no ID token; nothing was stored.",
                EnumCoreErrorCode.AUTHENTICATION_ERROR,
            )
        named = {str(sub) for sub in (claims.get("sub"), subject) if sub is not None}
        if previous is not None and named - {previous.subject}:
            raise _fail(
                "the sign-in server answered for another account; refused, "
                f"nothing was stored. {_sign_in_again(self._environment.name)}",
                EnumCoreErrorCode.AUTHENTICATION_ERROR,
            )
        email = _one_line(claims.get("email") or claims.get("preferred_username"))
        return ModelSignInSession(
            environment=self._environment.name,
            issuer=self._environment.issuer,
            client_id=self._environment.client_id,
            email=email or _one_line(str(claims.get("sub"))) or "",
            name=_one_line(claims.get("name")),
            subject=str(claims.get("sub")),
            token_endpoint=self._endpoint("token_endpoint"),
            revocation_endpoint=self._endpoint("revocation_endpoint"),
            access_token=SecretStr(access),
            refresh_token=SecretStr(refresh),
            access_expires_at=self._clock()
            + timedelta(seconds=_lasts(body.get("expires_in"))),
            long_lived=long_lived,
        )

    def _require_issuer(self, token: str, *, what: str) -> object:
        """Refuse a token of another issuer; its subject otherwise."""
        try:
            claims = jwt.decode(token, options={"verify_signature": False})
        except jwt.PyJWTError as exc:
            raise _fail(
                f"the {what} is not a readable token; nothing was stored.",
                EnumCoreErrorCode.AUTHENTICATION_ERROR,
            ) from exc
        issuer = claims.get("iss")
        if issuer != self._environment.issuer:
            raise _fail(
                f"the {what} was issued by {issuer!r}, not by "
                f"{self._environment.display_name}'s {self._environment.issuer}; refused, "
                "nothing was stored.",
                EnumCoreErrorCode.AUTHENTICATION_ERROR,
            )
        return claims.get("sub")

    def _verified_id_claims(
        self, id_token: str, *, nonce: str | None
    ) -> dict[str, object]:
        try:
            response = self._http.get(self._endpoint("jwks_uri"))
        except httpx.HTTPError as exc:
            raise self._unreachable(exc) from exc
        self._refuse_outage(response, any_error=True)
        try:
            page = response.json()
        except ValueError as exc:
            raise self._not_the_server() from exc
        try:
            keys = jwt.PyJWKSet.from_dict(page)
            kid = jwt.get_unverified_header(id_token).get("kid")
            key = next(k for k in keys.keys if k.key_id == kid)
            claims: dict[str, object] = jwt.decode(
                id_token,
                key.key,
                algorithms=["RS256"],
                audience=self._environment.client_id,
                issuer=self._environment.issuer,
                leeway=60,
                options={"require": ["exp", "sub"]},
            )
        except (
            jwt.PyJWTError,
            StopIteration,
            ValueError,
            AttributeError,
            TypeError,
        ) as exc:
            raise _fail(
                f"the ID token did not verify against {self._environment.display_name}'s "
                f"realm ({type(exc).__name__}); refused, nothing was stored.",
                EnumCoreErrorCode.AUTHENTICATION_ERROR,
            ) from exc
        if nonce is not None and claims.get("nonce") != nonce:
            raise _fail(
                "the ID token belongs to a different sign-in (nonce); refused, "
                "nothing was stored.",
                EnumCoreErrorCode.AUTHENTICATION_ERROR,
            )
        return claims


#: The longest an access token is trusted before it is refreshed.
_LONGEST_SECONDS: Final[int] = 24 * 60 * 60


def _lasts(value: object) -> int:
    """Seconds an access token lasts; 0, refreshed at the next use, when unreadable."""
    try:
        seconds = 0.0 if isinstance(value, bool) else float(str(value))
    except (ValueError, OverflowError):
        return 0
    return int(min(seconds, _LONGEST_SECONDS)) if seconds > 0 else 0


def _web_address(value: object) -> str:
    """A page a person may be sent to: one printable line, http or https only."""
    address = _one_line(value) or ""
    if not address.lower().startswith(("https://", "http://")):
        raise ValueError("not a web address")
    return address


def _one_line(value: object) -> str | None:
    """A name as one printable line, so it cannot move or recolour the screen."""
    if not isinstance(value, str):
        return None
    words = "".join(c if c.isprintable() else " " * c.isspace() for c in value)
    return " ".join(words.split()) or None


def same_server_session(one: str, other: str) -> bool:
    """Whether two access tokens name the same session at the realm.

    Revoking one of them would end the other: Keycloak drops the whole session.
    """
    try:
        sids = [
            jwt.decode(token, options={"verify_signature": False}).get("sid")
            for token in (one, other)
        ]
    except jwt.PyJWTError:
        return False
    return sids[0] is not None and sids[0] == sids[1]


def write_whole(path: Path, text: str, *, mode: int | None = None) -> None:
    """Replace a file in one step: a crash leaves the old file or the new one.

    Written beside it first, at ``mode`` (else the old file's) from the start.
    """
    target = path.resolve()
    part = target.with_name(f".{target.name}.{secrets.token_hex(6)}")
    if mode is None:
        mode = stat.S_IMODE(target.stat().st_mode) if target.exists() else 0o600
    try:
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            part.touch(mode=mode)
            part.chmod(mode)
            part.write_text(text)
            part.replace(target)
        finally:
            part.unlink(missing_ok=True)
    except OSError as exc:
        raise _fail(
            f"onex cannot write {path} ({exc.strerror or exc}). Check the folder's "
            "permissions and free space.",
            EnumCoreErrorCode.PERMISSION_DENIED,
        ) from exc


def _error_of(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return ""
    return str(body.get("error") or "") if isinstance(body, dict) else ""


class SignInTokenFile:
    """The person's token entries in the 0600 ``credentials.json`` (OMN-25070 AC8, AC9).

    Only the references it is given are read, written or removed, so the
    machine credential and every lane entry in the same file survive a sign-in
    and a sign-out.
    """

    def __init__(self, *, onex_home: Path) -> None:
        self._onex_home = onex_home

    @property
    def path(self) -> Path:
        return self._onex_home / "credentials.json"

    def read(self, ref: str) -> str | None:
        """One referenced value, or None when the file or the entry is absent."""
        if not self.path.exists():
            return None
        self._refuse_loose_mode()
        value = self._document().get(ref)
        return value if isinstance(value, str) else None

    def save(self, entries: Mapping[str, str]) -> None:
        """Merge ``{ref: value}`` into the file, keeping every other entry."""
        document = self._document()
        document.update(entries)
        self._write(document)

    def remove(self, refs: Iterable[str]) -> None:
        """Delete the named entries, keeping every other; absent ones are ignored."""
        names = set(refs)
        document = self._document()
        kept = {key: value for key, value in document.items() if key not in names}
        if kept != document:
            self._write(kept)

    def _damaged(self) -> bool:
        try:
            self._document()
        except ModelOnexError as exc:
            if exc.error_code != EnumCoreErrorCode.CONFIGURATION_PARSE_ERROR:
                raise
            return True
        return False

    def set_aside_damaged(self) -> Path | None:
        """Move an unreadable file out of the way, whole; None when it reads fine."""
        if not self._damaged():
            return None
        # Another program may be half way through writing it: look once more.
        time.sleep(0.5)
        if not self._damaged():
            return None
        kept = self.path.with_name(f"{self.path.name}.damaged-{secrets.token_hex(4)}")
        try:
            self.path.chmod(0o600)
            self.path.rename(kept)
        except OSError as exc:
            raise _fail(
                f"onex cannot write {self.path} ({exc.strerror or exc}).",
                EnumCoreErrorCode.PERMISSION_DENIED,
            ) from exc
        return kept

    def _refuse_loose_mode(self) -> None:
        mode = stat.S_IMODE(self.path.stat().st_mode)
        if mode & 0o077:
            raise _fail(
                f"{self.path} is mode {mode:04o}; it must be 0600 (owner-only). "
                "Refusing to read a group- or world-readable credential file. "
                f"Fix with: chmod 600 {self.path}",
                EnumCoreErrorCode.PERMISSION_DENIED,
            )

    def _document(self) -> dict[str, object]:
        if not self.path.exists():
            return {}
        try:
            document = json.loads(self.path.read_text())
        except OSError as exc:
            raise _fail(
                f"onex cannot read {self.path} ({exc.strerror or exc}).",
                EnumCoreErrorCode.PERMISSION_DENIED,
            ) from exc
        except ValueError as exc:
            raise _fail(
                f"{self.path} is not valid JSON; refusing to overwrite it and "
                "lose the credentials it may hold.",
                EnumCoreErrorCode.CONFIGURATION_PARSE_ERROR,
            ) from exc
        if not isinstance(document, dict):
            raise _fail(
                f"{self.path} must be a JSON object.",
                EnumCoreErrorCode.CONFIGURATION_PARSE_ERROR,
            )
        return {str(key): value for key, value in document.items()}

    def _write(self, document: dict[str, object]) -> None:
        # 0600 from the start, so a value is never on disk group- or world-readable,
        # not even briefly.
        write_whole(
            self.path, json.dumps(document, indent=2, sort_keys=True), mode=0o600
        )
