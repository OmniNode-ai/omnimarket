# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The HTTPS transport and the token source of the hook cloud sender (OMN-27000).

The transport posts one batch body with the bearer token and returns the door's status and JSON body;
a connection error or timeout raises ``OSError`` (httpx's transport errors are re-raised as such), so
the handler keeps every record. The token source resolves the reference the settings store holds:

* ``aws-sm:<profile>:<secret id>#<field>``: the field of the JSON secret, read with the AWS CLI under
  that profile (the operator machine's own SSO session; the nonprod store holds the door tokens).
* ``env:<VARIABLE>``: the process environment.
* ``file:<path under the home>#<VARIABLE>``: one ``VARIABLE=value`` line of a file under the home that
  only its owner can read (mode 0600 or tighter); a lab host with no AWS login holds its door token so.

The value is cached in memory only, never written or logged, and dropped when the door refuses it.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
from collections.abc import Mapping
from pathlib import Path

import httpx

from omnimarket.models.hook_cloud_send.model_hook_cloud_send import (
    ModelIngestReply,
)


class IngestTokenUnavailableError(RuntimeError):
    """The reference named no token this process could read."""


# What the AWS CLI writes to stderr, by the class of failure. Only the class name leaves this module: the
# stderr and stdout text are never copied into an error, a log line or an outcome. First match wins.
_AWS_ERROR_CLASSES: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "expired sign-in",
        (
            "token has expired",
            "expiredtoken",
            "error loading sso token",
            "error when retrieving token from sso",
            "sso session",
        ),
    ),
    ("denied read", ("accessdenied", "not authorized")),
    ("secret not found", ("resourcenotfoundexception",)),
    ("profile not found", ("config profile",)),
    ("no credentials", ("unable to locate credentials",)),
    ("rejected credentials", ("unrecognizedclientexception", "invalidclienttokenid")),
    ("endpoint unreachable", ("could not connect to the endpoint", "connect timeout")),
    ("throttled", ("throttlingexception",)),
)


def _aws_error_class(stderr: str) -> str:
    lowered = stderr.lower()
    for name, markers in _AWS_ERROR_CLASSES:
        if any(marker in lowered for marker in markers):
            return name
    return "unrecognised aws error"


class HttpsIngestTransport:
    """Posts with httpx; one client per process."""

    def __init__(self, client: httpx.Client | None = None) -> None:
        self._client = client or httpx.Client(http2=False)

    def post(
        self, url: str, token: str, body: bytes, timeout_s: float
    ) -> ModelIngestReply:
        try:
            response = self._client.post(
                url,
                content=body,
                headers={
                    "authorization": f"Bearer {token}",
                    "content-type": "application/json",
                },
                timeout=timeout_s,
            )
        except httpx.TransportError as exc:
            raise ConnectionError(f"{type(exc).__name__}: {exc}") from None
        try:
            parsed = response.json()
        except ValueError:
            parsed = {"text": response.text[:400]}
        body_map = parsed if isinstance(parsed, dict) else {"body": parsed}
        return ModelIngestReply(status=response.status_code, body=body_map)


class RefIngestToken:
    """Resolves a token reference; caches the value in memory until the door refuses it."""

    def __init__(
        self,
        environ: Mapping[str, str] | None = None,
        aws_cli: str | None = None,
        home: Path | None = None,
    ) -> None:
        self._environ = os.environ if environ is None else environ
        self._aws_cli = aws_cli
        self._home = home
        self._cached: tuple[str, str] | None = None

    def token(self, token_ref: str) -> str:
        if self._cached is not None and self._cached[0] == token_ref:
            return self._cached[1]
        value = self._resolve(token_ref)
        self._cached = (token_ref, value)
        return value

    def invalidate(self) -> None:
        self._cached = None

    def _resolve(self, token_ref: str) -> str:
        kind, _, rest = token_ref.partition(":")
        if kind == "env":
            value = self._environ.get(rest, "")
            if not value:
                raise IngestTokenUnavailableError(f"{rest} is not set")
            return value
        if kind == "file":
            return self._from_file(rest)
        if kind != "aws-sm":
            raise IngestTokenUnavailableError("unknown token reference kind")
        profile, _, locator = rest.partition(":")
        secret_id, _, field = locator.partition("#")
        cli = self._aws_cli or shutil.which("aws", path=self._environ.get("PATH"))
        if not cli:
            raise IngestTokenUnavailableError("the aws command is not on PATH")
        try:
            done = self._run_aws(cli, profile, secret_id)
        except subprocess.TimeoutExpired:
            raise IngestTokenUnavailableError(
                f"aws secretsmanager timed out for {secret_id}"
            ) from None
        if done.returncode != 0:
            raise IngestTokenUnavailableError(
                f"aws secretsmanager exited {done.returncode} for {secret_id}: "
                f"{_aws_error_class(done.stderr)}"
            )
        try:
            value = json.loads(done.stdout)[field]
        except (ValueError, KeyError, TypeError):
            raise IngestTokenUnavailableError(
                f"{secret_id} holds no field {field}"
            ) from None
        if not isinstance(value, str) or not value:
            raise IngestTokenUnavailableError(f"{secret_id} field {field} is empty")
        return value

    def _from_file(self, locator: str) -> str:
        relative, _, variable = locator.partition("#")
        home = self._home or Path(self._environ.get("HOME") or Path.home())
        home_root = os.path.realpath(home)
        resolved = os.path.realpath(os.path.join(home_root, relative))
        if os.path.commonpath([home_root, resolved]) != home_root:
            raise IngestTokenUnavailableError("a file reference stays under the home")
        path = Path(resolved)
        try:
            mode = path.stat().st_mode
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            raise IngestTokenUnavailableError(
                f"{relative} cannot be read: {type(exc).__name__}"
            ) from None
        if mode & (stat.S_IRWXG | stat.S_IRWXO):
            raise IngestTokenUnavailableError(
                f"{relative} is readable beyond its owner; chmod 600 it"
            )
        for line in text.splitlines():
            name, sep, value = line.strip().partition("=")
            if sep and name.strip() == variable:
                value = value.strip().strip('"').strip("'")
                if value:
                    return value
        raise IngestTokenUnavailableError(f"{relative} holds no {variable}")

    @staticmethod
    def _run_aws(
        cli: str, profile: str, secret_id: str
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                cli,
                "--profile",
                profile,
                "secretsmanager",
                "get-secret-value",
                "--secret-id",
                secret_id,
                "--query",
                "SecretString",
                "--output",
                "text",
            ],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )


__all__ = ["HttpsIngestTransport", "IngestTokenUnavailableError", "RefIngestToken"]
