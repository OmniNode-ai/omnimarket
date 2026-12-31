# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A stand-in cloud and a stand-in model server on this computer, for the tests of OMN-28703.

The cloud speaks HTTPS, as onex accepts nothing else for these routes. It is written from the code of
the sign-in realm, onex-api's token exchange and session routes, and this repository's batch-pull and
batch-ingest nodes, not from the node under test. It keeps every request byte for byte.
"""

from __future__ import annotations

import base64
import ipaddress
import json
import ssl
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Self
from urllib.parse import parse_qs, urlsplit

import jwt
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from omnibase_core.models.contracts.model_ingest_contract import compute_event_id
from omnibase_core.models.core.model_envelope_metadata import ModelEnvelopeMetadata
from omnibase_core.models.delegation.wire import ModelInferenceIntent
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_infra.utils.util_topic_event_type import derive_event_type_from_topic

from omnimarket.nodes import node_llm_delegation_call_effect
from omnimarket.nodes.contract_topics import contract_topic_of_payload
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_inference_intent import (
    TOPIC_INFERENCE_RESPONSE,
)

SUBJECT = "person-1"
EMAIL = "person@example.test"
TASK_TOPIC = contract_topic_of_payload(
    Path(str(node_llm_delegation_call_effect.__file__)).with_name("contract.yaml"),
    ModelInferenceIntent,
)
_SIGNING = "stand-in-signing-key-of-32-bytes-or-more"


def until(seen: Callable[[], object], seconds: float = 20.0) -> bool:
    """Whether ``seen`` came true in time."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if seen():
            return True
        time.sleep(0.02)
    return bool(seen())


def make_certificate(folder: Path) -> tuple[Path, Path]:
    """A certificate for 127.0.0.1 that a client trusts through SSL_CERT_FILE."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "stand-in cloud")])
    now = datetime.now(UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName(
                [x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
            ),
            critical=False,
        )
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    cert_path, key_path = folder / "cloud.pem", folder / "cloud.key"
    cert_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return cert_path, key_path


@dataclass(frozen=True)
class Heard:
    """One request as it arrived."""

    method: str
    path: str
    headers: dict[str, str]
    body: bytes
    status: int
    at: float


class _Server:
    """A threaded HTTP server whose ``answer`` a stand-in gives."""

    heard: list[Heard]

    def __init__(self) -> None:
        self.heard = []
        self._server: ThreadingHTTPServer | None = None
        self.port = 0
        self._tls: ssl.SSLContext | None = None
        #: How far this server's clock is ahead of this computer's.
        self.clock_ahead = timedelta(0)

    def now(self) -> datetime:
        return datetime.now(UTC) + self.clock_ahead

    def answer(
        self, method: str, path: str, headers: dict[str, str], body: bytes
    ) -> tuple[int, bytes] | None:
        raise NotImplementedError

    def start(self) -> None:
        stand_in = self

        class Handler(BaseHTTPRequestHandler):
            def serve(self) -> None:
                body = self.rfile.read(int(self.headers.get("content-length") or 0))
                headers = {k.lower(): v for k, v in self.headers.items()}
                reply = stand_in.answer(self.command, self.path, headers, body)
                stand_in.heard.append(
                    Heard(
                        self.command,
                        self.path,
                        headers,
                        body,
                        reply[0] if reply else 0,
                        time.monotonic(),
                    )
                )
                if reply is None:
                    self.close_connection = True
                    return
                self.send_response(reply[0])
                if reply[0] != 204:
                    self.send_header("content-length", str(len(reply[1])))
                self.end_headers()
                if reply[0] != 204:
                    self.wfile.write(reply[1])

            def __getattr__(self, name: str) -> Any:
                """One answer for every method: the base class looks for ``do_<method>``."""
                if name.startswith("do_"):
                    return self.serve
                raise AttributeError(name)

            def log_message(self, format: str, *args: object) -> None:
                """Quiet: the requests are in ``heard``."""

        class Quiet(ThreadingHTTPServer):
            daemon_threads = True

            def handle_error(self, request: object, client_address: object) -> None:
                """A client that went away is part of these tests."""

        self._server = Quiet(("127.0.0.1", self.port), Handler)
        if self._tls is not None:
            # The handshake is done in each connection's own thread: in the accept loop, one client
            # that leaves in the middle of it would hold up every other connection.
            self._server.socket = self._tls.wrap_socket(
                self._server.socket, server_side=True, do_handshake_on_connect=False
            )
        self.port = self._server.server_address[1]
        threading.Thread(
            target=self._server.serve_forever, args=(0.02,), daemon=True
        ).start()

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None

    def __enter__(self) -> Self:
        self.start()
        return self

    def __exit__(self, *_: object) -> None:
        self.stop()


class StandInModelServer(_Server):
    """An OpenAI-compatible server. Its error text quotes its own address and key, as real ones can."""

    def __init__(self, models: list[str], *, key: str | None = None) -> None:
        super().__init__()
        self.models = models
        self.key = key
        self.reply = "Paris"
        #: good, error, hang or half
        self.chat = "good"
        self.lists = True
        self.arrived = 0
        self.free = threading.Event()
        #: Many small servers answer one request after the other: the list waits for the chat.
        self.one_at_a_time = False
        self.chat_seconds = 0.0
        self.list_seconds = 0.0
        #: Whether a request for the model list is open now.
        self.listing = threading.Event()
        #: Cleared by a test, it holds the model list back until it is set again.
        self.list_free = threading.Event()
        self.list_free.set()
        #: What the server writes into an answer in place of the asked model and a plain id.
        self.names_itself: str | None = None
        self._turn = threading.Lock()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def refuse_new_calls(self) -> None:
        """The calls that are running go on; every new one is refused."""
        super().stop()

    def stop(self) -> None:
        """The process is gone, and each open call with it."""
        super().stop()
        self.free.set()

    def asked(self) -> list[dict[str, Any]]:
        return [json.loads(h.body) for h in self.heard if h.method == "POST"]

    def asked_now(self) -> bool:
        """Whether a task's question has arrived, answered or not."""
        return self.arrived > 0

    def answer(
        self, method: str, path: str, headers: dict[str, str], body: bytes
    ) -> tuple[int, bytes] | None:
        if not self.one_at_a_time:
            return self._answer(path, headers, body)
        with self._turn:
            return self._answer(path, headers, body)

    def _answer(
        self, path: str, headers: dict[str, str], body: bytes
    ) -> tuple[int, bytes] | None:
        given = headers.get("authorization", "")
        quoted = f"refused {given} at {self.url} (127.0.0.1:{self.port})"
        if self.key is not None and given != f"Bearer {self.key}":
            return 401, json.dumps({"error": {"message": quoted}}).encode()
        if urlsplit(path).path == "/v1/models":
            self.listing.set()
            time.sleep(self.list_seconds)
            self.list_free.wait(20)
            self.listing.clear()
            if not self.lists:
                return 500, quoted.encode()
            return 200, json.dumps(
                {"object": "list", "data": [{"id": m} for m in self.models]}
            ).encode()
        # Read before the test hears of the question: it may set another one for the next question.
        chat = self.chat
        self.arrived += 1
        time.sleep(self.chat_seconds)
        if chat == "hang":
            self.free.wait(30)
            return None
        if chat == "half":
            return 200, b'{"id": "half", "choices": [{"mess'
        if chat == "error":
            return 500, json.dumps({"error": {"message": quoted}}).encode()
        asked = json.loads(body)
        return 200, json.dumps(
            {
                "id": self.names_itself or "chatcmpl-own",
                "model": self.names_itself or asked["model"],
                "choices": [
                    {
                        "message": {"content": self.reply},
                        "finish_reason": self.names_itself or "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": 3,
                    "completion_tokens": 2,
                    "total_tokens": 5,
                },
            }
        ).encode()


@dataclass
class _Session:
    computer: str
    models: tuple[str, ...]
    expires_at: datetime


@dataclass
class _Task:
    computer: str
    wire: dict[str, Any]
    name: str


class StandInCloud(_Server):
    """One environment: the sign-in realm, the token exchange, the sessions, the pull and the answers."""

    def __init__(self, certificate: tuple[Path, Path]) -> None:
        super().__init__()
        self._tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self._tls.minimum_version = ssl.TLSVersion.TLSv1_2
        self._tls.load_cert_chain(*certificate)
        self.tenant = uuid.uuid4()
        self.slug = "stand-in-account"
        self.attach_token_seconds = 300.0
        self.session_seconds = 200.0
        #: The longest wait of a pull without a task. The real gateway waits as long as it is asked to.
        self.pull_seconds = 0.2
        self.sign_in_seconds = 300
        #: Answers this status to a route's last word, such as {"attach": 503}.
        self.refuse: dict[str, int] = {}
        #: Routes whose next request, and only that one, gets a 503.
        self.refuse_once: set[str] = set()
        #: As the real gateway after a long sleep: a heartbeat gets 200, the end, and an old time.
        self.ends_sessions = False
        self.refusal_text = "refused"
        self.realm_refuses = False
        self.sign_ins: set[str] = set()
        self.sessions: dict[str, _Session] = {}
        self.tasks: list[_Task] = []
        self.attached_models: list[tuple[str, ...]] = []
        self.detached = 0
        #: Detaches that came after their session's end.
        self.too_late = 0
        self.answers: list[dict[str, Any]] = []
        #: The tasks that ended as "computer away". As in the cloud's own call: a detach ends each waiting
        #: task of a computer that has no session left, and what the computer says later is not read.
        self.ended: set[str] = set()
        #: A batch with an answer that holds these words is refused whole, as one that is too large.
        self.refuses_words: str | None = None
        #: The body of the next heartbeat's answer, in place of the right one.
        self.odd_heartbeat: bytes | None = None
        #: What happened, in order: attach, detach, revoke.
        self.story: list[str] = []
        self._number = 0

    @property
    def url(self) -> str:
        return f"https://127.0.0.1:{self.port}"

    @property
    def issuer(self) -> str:
        return f"{self.url}/realm"

    # -- what a test does and looks at -------------------------------------

    def offered(self) -> list[str]:
        """The models tasks can go to now."""
        return [m for s in self.sessions.values() for m in s.models]

    def computers(self) -> set[str]:
        return {json.loads(h.body)["edge_instance_id"] for h in self.heard_at("attach")}

    def heard_at(self, route: str) -> list[Heard]:
        return [h for h in self.heard if urlsplit(h.path).path.endswith(f"/{route}")]

    def new_sign_in(self, *, subject: str = SUBJECT) -> str:
        self._number += 1
        token = jwt.encode(
            {
                "iss": self.issuer,
                "sub": subject,
                "n": self._number,
                "exp": time.time() + self.sign_in_seconds,
            },
            _SIGNING,
            algorithm="HS256",
        )
        self.sign_ins.add(token)
        return token

    def send_task(
        self,
        computer: str,
        *,
        addressed_to: str | None = None,
        prompt: str = "What is the capital of France?",
        timeout: float = 30.0,
        sent: datetime | None = None,
        twice: bool = False,
        extra_headers: dict[str, str] | None = None,
    ) -> str:
        """Put a task on the bus for ``computer``, as the cloud's own call does; its correlation id."""
        intent = ModelInferenceIntent(
            base_url="https://a-cloud-provider.invalid/v1/chat/completions",
            model="the-model-the-task-named",
            system_prompt="Answer in one word.",
            prompt=prompt,
            max_tokens=64,
            timeout_seconds=timeout,
            correlation_id=uuid.uuid4(),
            route="own-machine",
            provider=addressed_to or computer,
            tenant_id=str(self.tenant),
            extra_headers=extra_headers,
        )
        now = sent or self.now()
        envelope = ModelEventEnvelope[object](
            payload=intent.model_dump(mode="json"),
            correlation_id=intent.correlation_id,
            envelope_timestamp=now,
            event_type=derive_event_type_from_topic(TASK_TOPIC),
            tenant_id=str(self.tenant),
            metadata=ModelEnvelopeMetadata(
                tags={
                    "source_tenant_id": str(self.tenant),
                    "source_tenant_principal_id": f"t-{self.tenant.hex}",
                }
            ),
        )
        value = envelope.model_dump_json().encode()
        headers = {
            "source": "llm-delegation-call",
            "event_type": TASK_TOPIC,
            "timestamp": now.isoformat(),
            "correlation_id": str(intent.correlation_id),
            "destination": computer,
        }
        wire = {
            "event_id": compute_event_id(
                TASK_TOPIC, None, value, {k: v.encode() for k, v in headers.items()}
            ),
            "topic": TASK_TOPIC,
            "key": None,
            "headers": headers,
            "value": base64.b64encode(value).decode(),
        }
        for _ in range(2 if twice else 1):
            self.tasks.append(_Task(computer, wire, str(intent.correlation_id)))
        return str(intent.correlation_id)

    def answer_to(self, task: str) -> dict[str, Any] | None:
        if task in self.ended:
            return None
        return next((a for a in self.answers if a["correlation_id"] == task), None)

    # -- the routes --------------------------------------------------------

    def answer(
        self, method: str, path: str, headers: dict[str, str], body: bytes
    ) -> tuple[int, bytes] | None:
        parts = urlsplit(path)
        route = parts.path.rpartition("/")[2]
        if route in self.refuse_once:
            self.refuse_once.remove(route)
            return 503, b"{}"
        if route in self.refuse:
            return self.refuse[route], json.dumps(
                {"detail": self.refusal_text, "error": "refused"}
            ).encode()
        if parts.path.startswith("/realm/"):
            return self._realm(route)
        bearer = headers.get("authorization", "").removeprefix("Bearer ")
        if route == "gateway-token":
            return self._exchange(bearer)
        if not self._lets_in(bearer):
            return 401, b'{"error": "token-refused"}'
        asked = json.loads(body) if body else {}
        if route == "attach":
            return self._attach(asked)
        if route == "heartbeat":
            if asked["session_id"] not in self.sessions:
                return 404, b'{"error": "no-session"}'
            if self.odd_heartbeat is not None:
                odd, self.odd_heartbeat = self.odd_heartbeat, None
                return 200, odd
            ended = self.ends_sessions
            seen = self.now() - timedelta(hours=1 if ended else 0)
            return 200, json.dumps(
                {
                    "session": {"last_heartbeat_at": seen.isoformat()},
                    "termination_reason": "EXPIRED" if ended else None,
                }
            ).encode()
        if route == "detach":
            return self._detach(asked["session_id"])
        if route == "batch-pull":
            return self._pull(parse_qs(parts.query))
        if route == "batch-ingest":
            given = [
                json.loads(base64.b64decode(record["value"]))["payload"]
                for record in asked["records"]
                if record["topic"].endswith(TOPIC_INFERENCE_RESPONSE)
            ]
            words = self.refuses_words
            if words is not None and any(words in a["content"] for a in given):
                return 422, b'{"error": "record-exceeds-kafka-limit"}'
            self.answers += given
            return 200, b"{}"
        return 404, b"{}"

    def _realm(self, route: str) -> tuple[int, bytes]:
        if route == "openid-configuration":
            return 200, json.dumps(
                {
                    "issuer": self.issuer,
                    "token_endpoint": f"{self.issuer}/token",
                    "revocation_endpoint": f"{self.issuer}/revoke",
                }
            ).encode()
        if route == "revoke":
            self.story.append("revoke")
            self.sign_ins.clear()
            return 200, b"{}"
        if self.realm_refuses:
            return 400, b'{"error": "invalid_grant"}'
        return 200, json.dumps(
            {
                "access_token": self.new_sign_in(),
                "refresh_token": f"refresh-{self._number}",
                "expires_in": self.sign_in_seconds,
            }
        ).encode()

    def _exchange(self, bearer: str) -> tuple[int, bytes]:
        if bearer not in self.sign_ins:
            return 401, b'{"detail": "Authentication failed"}'
        self._number += 1
        token = jwt.encode(
            {
                "aud": "gateway-attach",
                "tenant_id": str(self.tenant),
                "tenant_slug": self.slug,
                "n": self._number,
                "exp": time.time() + self.attach_token_seconds,
            },
            _SIGNING,
            algorithm="HS256",
        )
        return 200, json.dumps(
            {
                "access_token": token,
                "token_type": "Bearer",
                "expires_in": self.attach_token_seconds,
            }
        ).encode()

    @staticmethod
    def _lets_in(bearer: str) -> bool:
        try:
            jwt.decode(
                bearer, _SIGNING, algorithms=["HS256"], audience="gateway-attach"
            )
        except jwt.PyJWTError:
            return False
        return True

    def _attach(self, asked: dict[str, Any]) -> tuple[int, bytes]:
        models = tuple(asked.get("served_models", ()))
        self.story.append(f"attach {len(models)}")
        self.attached_models.append(models)
        session = str(uuid.uuid4())
        # As the real gateway: an earlier session of the same computer stays until its own detach.
        now = self.now()
        ends = now + timedelta(seconds=self.session_seconds)
        self.sessions[session] = _Session(asked["edge_instance_id"], models, ends)
        renew = now + timedelta(seconds=self.session_seconds * 0.6)
        return 200, json.dumps(
            {
                "session": {
                    "session_id": session,
                    "tenant_id": str(self.tenant),
                    "tenant_slug": self.slug,
                    "principal_id": f"t-{self.tenant.hex}",
                    "keycloak_client_id": f"t-{self.tenant.hex}",
                    "edge_instance_id": asked["edge_instance_id"],
                    "status": "ACTIVE",
                    "attached_at": now.isoformat(),
                    "last_heartbeat_at": now.isoformat(),
                    "expires_at": ends.isoformat(),
                    "served_models": models,
                },
                "heartbeat_interval_seconds": 1,
                "renewal": {
                    "mode": "RE_ATTACH",
                    "session_expires_at": ends.isoformat(),
                    "renew_not_before": renew.isoformat(),
                    "renew_at": renew.isoformat(),
                    "margin_seconds": 60,
                    "jitter_seconds": 0,
                },
            }
        ).encode()

    def _detach(self, name: str) -> tuple[int, bytes]:
        """As the real gateway: past its end the session is only forgotten there. No event says so, the
        caller waits for one and gets 503, and tasks can still be sent to the computer."""
        held = self.sessions.get(name)
        if held is None:
            return 404, b'{"detail": "gateway session not found"}'
        if self.now() >= held.expires_at:
            self.too_late += 1
            time.sleep(1)
            return 503, b'{"detail": "gateway detach could not be completed"}'
        self.story.append("detach")
        self.detached += 1
        del self.sessions[name]
        if not any(s.computer == held.computer for s in self.sessions.values()):
            self.ended |= {
                task.name
                for task in self.tasks
                if task.computer == held.computer and self.answer_to(task.name) is None
            }
        return 200, b"{}"

    def _pull(self, query: dict[str, list[str]]) -> tuple[int, bytes]:
        computer = query["runtime_id"][0]
        if not any(s.computer == computer for s in self.sessions.values()):
            return 403, b'{"error": "runtime-not-in-tenant"}'
        start = int(query["cursor"][0]) if "cursor" in query else 0
        until(
            lambda: len(self.tasks) > start,
            min(float(query["wait"][0]), self.pull_seconds),
        )
        records = [t.wire for t in self.tasks[start:] if t.computer == computer]
        if len(self.tasks) == start:
            return 204, b""
        return 200, json.dumps(
            {"records": records, "next_cursor": str(len(self.tasks))}
        ).encode()


def write_environments(path: Path, clouds: dict[str, StandInCloud]) -> None:
    path.write_text(
        json.dumps(
            {
                "default_environment": next(iter(clouds)),
                "environments": {
                    name: {
                        "label": f"the stand-in {name}",
                        "issuer": cloud.issuer,
                        "client_id": "onex-cli",
                        "dashboard": cloud.url,
                        "gateway": cloud.url,
                    }
                    for name, cloud in clouds.items()
                },
            }
        )
    )


__all__ = [
    "EMAIL",
    "SUBJECT",
    "TASK_TOPIC",
    "Heard",
    "StandInCloud",
    "StandInModelServer",
    "make_certificate",
    "until",
    "write_environments",
]
