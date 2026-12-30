# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The image labels read node: the stored time limit, the reading rule's edges and its contract (OMN-26906, AC5).

Every name is invented. The settings store is replaced at its seam and the registry answers from memory, except the
redirect case, which uses two real servers on the loopback interface.
"""

from __future__ import annotations

import hashlib
import json
import threading
import tomllib
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml

from omnimarket.handlers.overlay_store import declared_source
from omnimarket.models.image_labels.model_image_labels import (
    ModelImageLabelsReadRequest,
    ModelImageLabelsReadSettings,
    ModelImageRead,
)
from omnimarket.nodes.node_image_labels_read_effect.handlers.handler_image_labels_read import (
    HandlerImageLabelsRead,
)

pytestmark = pytest.mark.unit

NODE = "node_image_labels_read_effect"
KEY = "registry_call_timeout_seconds"
ADDRESS = "http://registry.invented.test:5000"
CONTRACT = (
    Path(__file__).parents[3] / "src" / "omnimarket" / "nodes" / NODE / "contract.yaml"
)


def _sha(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


class _Images:
    def __init__(self) -> None:
        self.answers: dict[str, bytes] = {}

    def put(self, kind: str, document: Any) -> str:
        data = json.dumps(document).encode()
        self.answers[f"{kind}/{_sha(data)}"] = data
        return _sha(data)

    def image(self, labels: dict[str, str]) -> str:
        blob = self.put("blobs", {"config": {"Labels": labels}})
        return self.put("manifests", {"config": {"digest": blob}})


class _Store:
    def __init__(self, document: Any) -> None:
        self.document = document
        self.asked: list[str] = []

    async def read_current(self, overlay_id: str) -> dict[str, Any] | None:
        self.asked.append(overlay_id)
        if isinstance(self.document, Exception):
            raise self.document
        return None if self.document is None else {"document": self.document}


def _declare(monkeypatch: pytest.MonkeyPatch, store: _Store | None) -> None:
    monkeypatch.setattr(
        declared_source, "resolve_declared_overlay_store", lambda *_a, **_k: store
    )


def _read(address: str, image: str) -> ModelImageRead:
    return HandlerImageLabelsRead().handle(
        ModelImageLabelsReadRequest(registry_address=address, image=image)
    )


@pytest.fixture
def images(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Images]:
    registry = _Images()
    calls: list[dict[str, Any]] = []

    def get(url: str, **options: Any) -> httpx.Response:
        calls.append(options)
        kind, ref = url.split("/")[-2:]
        return httpx.Response(
            200,
            content=registry.answers[f"{kind}/{ref}"],
            request=httpx.Request("GET", url),
        )

    monkeypatch.setattr(httpx, "get", get)
    registry.calls = calls
    return registry


def test_the_stored_time_limit_is_what_each_call_waits(
    monkeypatch: pytest.MonkeyPatch, images: _Images
) -> None:
    store = _Store({KEY: 7})
    _declare(monkeypatch, store)
    digest = images.image({"a": "b"})
    read = _read(ADDRESS, f"invented/runtime@{digest}")
    assert (read.image, read.labels, read.reason) == (
        f"invented/runtime@{digest}",
        ({"a": "b"},),
        "",
    )
    assert [call["timeout"] for call in images.calls] == [7, 7]
    assert store.asked == [NODE]


@pytest.mark.parametrize(
    "store",
    [
        None,
        _Store(None),
        _Store({}),
        _Store({KEY: 0}),
        _Store({KEY: "soon"}),
        _Store({KEY: 7, "other": 1}),
        _Store(ConnectionError("no answer")),
    ],
    ids=["no_store", "no_record", "no_key", "zero", "text", "extra_key", "silent"],
)
def test_an_unread_time_limit_refuses_without_a_registry_call(
    monkeypatch: pytest.MonkeyPatch, images: _Images, store: _Store | None
) -> None:
    _declare(monkeypatch, store)
    digest = images.image({"a": "b"})
    read = _read(ADDRESS, f"invented/runtime@{digest}")
    assert read.labels == ()
    assert KEY in read.reason
    assert images.calls == []


def test_an_answer_that_is_not_what_the_digest_names_is_refused(
    monkeypatch: pytest.MonkeyPatch, images: _Images
) -> None:
    _declare(monkeypatch, _Store({KEY: 7}))
    digest = images.image({"a": "b"})
    other = images.image({"a": "c"})
    images.answers[f"manifests/{digest}"] = images.answers[f"manifests/{other}"]
    read = _read(ADDRESS, f"invented/runtime@{digest}")
    assert (read.labels, read.reason) == ((), "registry descriptor mismatch")


@pytest.mark.parametrize("attestation_only", [False, True], ids=["empty", "attested"])
def test_an_index_with_no_runnable_manifest_is_refused(
    monkeypatch: pytest.MonkeyPatch, images: _Images, attestation_only: bool
) -> None:
    _declare(monkeypatch, _Store({KEY: 7}))
    entry = {
        "digest": _sha(b"never stored"),
        "annotations": {"vnd.docker.reference.type": "attestation-manifest"},
    }
    digest = images.put("manifests", {"manifests": [entry] if attestation_only else []})
    read = _read(ADDRESS, f"invented/runtime@{digest}")
    assert (read.labels, read.reason) == ((), "no runnable manifest")


class _Server:
    def __init__(self, host: str, answer: Any) -> None:
        seen: list[dict[str, str]] = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                seen.append({k.lower(): v for k, v in self.headers.items()})
                status, headers, body = answer(self.path)
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_args: Any) -> None:
                return

        self.seen = seen
        self.server = ThreadingHTTPServer((host, 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def test_a_redirect_to_another_host_carries_no_login(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _declare(monkeypatch, _Store({KEY: 7}))
    monkeypatch.setenv("NO_PROXY", "*")
    held = _Images()
    digest = held.image({"a": "b"})

    def blob(path: str) -> tuple[int, dict[str, str], bytes]:
        kind, ref = path.split("/")[-2:]
        return 200, {}, held.answers[f"{kind}/{ref}"]

    elsewhere = _Server("127.0.0.1", blob)
    first = _Server(
        "127.0.0.1",
        lambda path: (
            307,
            {"Location": f"http://localhost:{elsewhere.port}{path}"},
            b"",
        ),
    )
    try:
        read = _read(f"http://127.0.0.1:{first.port}", f"invented/runtime@{digest}")
    finally:
        first.close()
        elsewhere.close()
    assert read.labels == ({"a": "b"},), read.reason
    assert elsewhere.seen
    for headers in elsewhere.seen:
        assert not {"authorization", "cookie", "proxy-authorization"} & set(headers)


def test_the_contract_declares_the_stored_setting_and_holds_no_value() -> None:
    contract = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    declared = contract["stored_limits"]
    assert declared["overlay_id"] == NODE
    assert set(declared["keys"]) == set(ModelImageLabelsReadSettings.model_fields)
    assert set(declared["keys"][KEY]) == {"type", "unit", "meaning"}
    assert contract["metadata"]["transport_type"] == "http"


def test_the_node_is_registered_and_publishes_nothing() -> None:
    contract = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    assert contract["event_bus"] == {"subscribe_topics": [], "publish_topics": []}
    project = tomllib.loads(
        (CONTRACT.parents[4] / "pyproject.toml").read_text(encoding="utf-8")
    )
    registered = project["project"]["entry-points"]["onex.nodes"]
    assert registered[NODE] == f"omnimarket.nodes.{NODE}"
