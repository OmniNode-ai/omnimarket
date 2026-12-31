# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One environment's cloud on this computer: a real HTTP server with onex-api's provider key routes.

Written from the code of onex-api's inference credentials router as it was on 2026-12-30 and, for
the old server, on 8 December; not from the node. The bodies and answers of a save are the request
and response models that router imports. A path it does not serve answers 404 here too.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Self
from urllib.parse import unquote

from pydantic import ValidationError

from omnimarket.models.model_inference_credential_create_request import (
    ModelInferenceCredentialCreateRequest,
)
from omnimarket.models.model_inference_credential_response import (
    ModelInferenceCredentialResponse,
)

#: The router's prefix: GET lists, POST saves, PATCH {ref}/models changes.
KEYS_PATH = "/v1/tenants/me/inference-credentials"
#: Whose cloud key a request carries: its account's id and name.
WHOAMI_PATH = "/v1/whoami"
TEAM_A = ("5f0d7a52-0c1e-4b5e-9a53-0d8a4c1b2e01", "team-a")
TEAM_B = ("9c2b6e14-7d3f-4c08-8e61-3b7f5a9d0c02", "team-b")
_START = datetime(2026, 12, 1, tzinfo=UTC)


@dataclass(frozen=True)
class Heard:
    """One request as it arrived."""

    method: str
    path: str
    headers: str
    body: str


@dataclass
class StandInCloud:
    """What this environment holds, how it answers, and every request it heard."""

    cloud_key: str
    #: The account of ``cloud_key``.
    account: tuple[str, str] = TEAM_A
    #: More cloud keys that this server takes, each with its account.
    other_keys: dict[str, tuple[str, str]] = field(default_factory=dict)
    #: Answer this status and text to who the cloud key is; a server without the route: 404.
    whoami_answer: tuple[int, str] | None = None
    #: Close the connection when asked who the cloud key is.
    whoami_silent: bool = False
    #: The server of 8 December: no models or version in the list, no change route.
    old: bool = False
    #: Do the write, then close the connection without an answer.
    drop_after_write: bool = False
    #: Do the write, then answer this instead.
    answer_after_write: tuple[int, dict[str, Any]] | None = None
    #: Store the key, fail to record it, revoke it and answer 503.
    takes_back: bool = False
    #: Close the connection without an answer and write nothing.
    drop_before_write: bool = False
    #: Happens as a write arrives, before it is judged: someone else in the account.
    meanwhile: Callable[[], object] | None = None
    #: Answer every write with a 307 to this address.
    redirect_writes_to: str | None = None
    #: Answer this status and body to every write.
    refuse_write: tuple[int, dict[str, Any]] | None = None
    #: Answer this status and text to every list read.
    list_answer: tuple[int, str] | None = None
    #: List reads after a write that do not show it yet, as the real projection lags.
    lag: int = 0
    rows: list[dict[str, Any]] = field(default_factory=list)
    heard: list[Heard] = field(default_factory=list)
    _pending: list[dict[str, Any]] = field(default_factory=list)
    #: The keys the server of dev recorded for each provider.
    _recorded: dict[str, set[str]] = field(default_factory=dict)
    _saves: dict[str, tuple[dict[str, Any], tuple[int, dict[str, Any]]]] = field(
        default_factory=dict
    )
    _reads_left: int = 0
    _server: ThreadingHTTPServer | None = None

    @property
    def url(self) -> str:
        assert self._server is not None
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def heard_of(self, method: str) -> list[Heard]:
        return [one for one in self.heard if one.method == method]

    def add(
        self,
        provider: str,
        models: list[str] | None,
        *,
        revoked: bool = False,
        name: str | None = None,
    ) -> dict[str, Any]:
        """A key saved on the web page. It retires what every save retires."""
        row = self._new_row(provider, models, name or provider)
        if revoked:
            row["revoked_at"] = row["created_at"]
        self._retire_before(row)
        self.rows.append(row)
        return row

    def _new_row(
        self, provider: str, models: list[str] | None, name: str
    ) -> dict[str, Any]:
        """Each is newer than the one before."""
        count = len(self.rows) + len(self._pending) + 1
        when = _START + timedelta(hours=count)
        return {
            "api_key_ref": f"cred_tenant_{provider}_{count}",
            "name": name,
            "provider": provider,
            "created_at": when.isoformat(),
            "revoked_at": None,
            "models": models,
            "version": 1,
        }

    @property
    def pending(self) -> bool:
        """Whether a stored key is not in the list yet."""
        return bool(self._pending)

    def active(self, provider: str) -> list[dict[str, Any]]:
        return [
            r for r in self.rows if r["provider"] == provider and not r["revoked_at"]
        ]

    def listed(self) -> list[dict[str, Any]]:
        """Newest first, revoked ones too."""
        if self._pending:
            if self._reads_left == 0:
                self.rows += self._pending
                self._pending = []
            self._reads_left -= 1
        rows = sorted(self.rows, key=lambda r: str(r["created_at"]), reverse=True)
        if not self.old:
            return rows
        return [
            {k: v for k, v in r.items() if k not in ("models", "version")} for r in rows
        ]

    def _retire_before(self, row: dict[str, Any]) -> None:
        """The server of 8 December retires every earlier key that the list shows at that
        moment: one that is not listed yet stays active. That of dev retires each key it has a
        record of, listed or not, and goes by the list only when it has no record."""
        recorded = self._recorded.setdefault(row["provider"], set())
        if self.old or not recorded:
            earlier = self.active(row["provider"])
        else:
            earlier = [
                r for r in self.rows + self._pending if r["api_key_ref"] in recorded
            ]
        for one in earlier:
            one["revoked_at"] = one["revoked_at"] or row["created_at"]
        recorded.add(row["api_key_ref"])

    def save(
        self, body: dict[str, Any], save_id: str | None = None
    ) -> tuple[int, dict[str, Any]]:
        """One save id gives one key; the server of 8 December does not read it."""
        if save_id is None or self.old:
            return self._store(body)
        earlier = self._saves.get(save_id)
        if earlier is not None:
            if earlier[0] != body:
                return 409, {
                    "detail": {
                        "code": "CREDENTIAL_SAVE_ID_REUSED",
                        "message": "This save was already used for a different key.",
                    }
                }
            return earlier[1]
        answer = self._store(body)
        if self.takes_back:
            return 503, {"detail": "failed to register inference credential"}
        if answer[0] == 201:
            self._saves[save_id] = (body, answer)
        return answer

    def _store(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        try:
            asked = ModelInferenceCredentialCreateRequest.model_validate(body)
        except ValidationError as exc:
            # The server's own check: a list, without what was sent.
            return 422, {
                "detail": [
                    {"type": e["type"], "loc": ["body", *e["loc"]], "msg": e["msg"]}
                    for e in exc.errors(include_input=False)
                ]
            }
        row = self._new_row(asked.provider, asked.models, asked.name)
        if self.takes_back:
            row["revoked_at"] = row["created_at"]
        else:
            self._retire_before(row)
        if self.lag:
            self._pending.append(row)
            self._reads_left = self.lag
        else:
            self.rows.append(row)
        stored = ModelInferenceCredentialResponse(
            api_key_ref=row["api_key_ref"],
            name=asked.name,
            provider=asked.provider,
            models=asked.models or [],
            created_at=row["created_at"],
        )
        return 201, stored.model_dump(mode="json")

    def change(self, ref: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        row = next(
            (r for r in self.rows if r["api_key_ref"] == ref and not r["revoked_at"]),
            None,
        )
        if row is None:
            return 404, {"detail": "inference credential not found"}
        if body.get("expected_version") != row["version"]:
            return 409, {
                "detail": {
                    "code": "CREDENTIAL_MODELS_VERSION_CONFLICT",
                    "message": "The models changed somewhere else; nothing was saved.",
                }
            }
        row["models"] = body["models"]
        row["version"] += 1
        return 200, {"models": row["models"], "version": row["version"]}

    def who(self, cloud_key: str | None) -> tuple[str, str] | None:
        """The account of a cloud key; None for one that this server does not take."""
        if cloud_key == self.cloud_key:
            return self.account
        return self.other_keys.get(cloud_key or "")

    def _whoami(self, account: tuple[str, str]) -> tuple[int, str] | None:
        if self.whoami_silent:
            return None
        said = {"tenant_id": account[0], "tenant_slug": account[1]}
        return self.whoami_answer or (200, json.dumps(said))

    def answer(
        self, method: str, path: str, body: str, save_id: str | None
    ) -> tuple[int, str] | None:
        """The status and text for one request; None closes the connection."""
        if method == "GET" and path == KEYS_PATH:
            return self.list_answer or (200, json.dumps(self.listed()))
        writes = {("POST", KEYS_PATH)}
        ref = path.removeprefix(f"{KEYS_PATH}/").removesuffix("/models")
        if not self.old:
            writes.add(("PATCH", f"{KEYS_PATH}/{ref}/models"))
        if (method, path) not in writes:
            return 404, json.dumps({"detail": "Not Found"})
        if self.meanwhile is not None:
            self.meanwhile()
        if self.redirect_writes_to is not None:
            return 307, ""
        if self.drop_before_write:
            return None
        if self.refuse_write is not None:
            return self.refuse_write[0], json.dumps(self.refuse_write[1])
        asked = json.loads(body)
        status, said = (
            self.save(asked, save_id)
            if method == "POST"
            else self.change(unquote(ref), asked)
        )
        if self.answer_after_write is not None:
            status, said = self.answer_after_write
        return None if self.drop_after_write else (status, json.dumps(said))

    def __enter__(self) -> Self:
        cloud = self

        class Handler(BaseHTTPRequestHandler):
            def serve(self) -> None:
                size = int(self.headers.get("content-length") or 0)
                body = self.rfile.read(size).decode()
                cloud.heard.append(
                    Heard(self.command, self.path, str(self.headers), body)
                )
                account = cloud.who(self.headers.get("x-api-key"))
                if account is None:
                    reply: tuple[int, str] | None = (
                        401,
                        json.dumps({"detail": "Unauthorized"}),
                    )
                elif (self.command, self.path) == ("GET", WHOAMI_PATH):
                    reply = cloud._whoami(account)
                else:
                    save_id = self.headers.get("Idempotency-Key")
                    reply = cloud.answer(self.command, self.path, body, save_id)
                if reply is None:
                    self.close_connection = True
                    return
                raw = reply[1].encode()
                self.send_response(reply[0])
                self.send_header("content-length", str(len(raw)))
                if reply[0] == 307:
                    # Never the request's own path: a header takes no sent text.
                    self.send_header(
                        "location", f"{cloud.redirect_writes_to}{KEYS_PATH}"
                    )
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, format: str, *args: object) -> None:
                """Quiet: the requests are in ``heard``."""

        for method in ("GET", "POST", "PATCH", "DELETE"):
            setattr(Handler, f"do_{method}", Handler.serve)
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(
            target=self._server.serve_forever, args=(0.02,), daemon=True
        ).start()
        return self

    def __exit__(self, *_: object) -> None:
        assert self._server is not None
        self._server.shutdown()
        self._server.server_close()
