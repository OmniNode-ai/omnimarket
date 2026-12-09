# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A key set with ``onex secret set`` never reaches a local dashboard HTTP response.

The value stays in the local store by design (the delegate needs it), and the
local dashboard serves every contract-declared exposure from that same file. So
the only thing standing between a provider key and the browser is what each
read chooses to return. This file reads every response the dashboard can give
for that store and looks for the key in each body.

Each check names the failure it exists to catch:

* F1  an exposure serves a column that holds the value;
* F2  an error body (an unknown topic, a refused tenant) echoes a stored row;
* F3  an exposure that is not tenant-scoped serves the raw store table the
      value lives in;
* F4  after a re-set or a delete, the earlier value is still reachable;
* F5  a false pass: nothing was read, or the value was never in the store
      being served. Two controls guard it: the store file holds the value, and
      the credentials exposure answers 200 with that key's row.

The store is the one a laptop install has: the real CLI writes the key and
folds the credential events into it, and the app is the real local dashboard
over the real, contract-declared topic map.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import quote

import pytest
from click.testing import CliRunner
from fastapi.testclient import TestClient

from omnimarket.cli.cli_secret import models_group, secret_group
from omnimarket.local_deployment.tenant_identity import (
    reset_local_tenant_identity_cache,
)
from omnimarket.nodes.node_local_dashboard_serve_effect.handlers.handler_local_dashboard_serve import (
    create_dashboard_app,
)
from omnimarket.nodes.node_projection_read_effect.handlers.handler_projection_read import (
    HandlerProjectionRead,
)
from omnimarket.nodes.node_projection_read_effect.ports.sqlite_row_source import (
    SqliteTableRowSource,
)
from omnimarket.projection.discovery import build_projection_topic_map

pytestmark = pytest.mark.unit

_REF = "llm.openrouter.api_key"
_FIRST = "sk-or-v1-planted-omn20950-http-first-0123456789abcdef"
_SECOND = "sk-or-v1-planted-omn20950-http-second-fedcba9876543210"
_CREDENTIALS = "onex.snapshot.projection.tenant-credentials.v1"
_CONTROL = "omn20816-log-capture-positive-control"
_OTHER_TENANT = "00000000-0000-4000-8000-000000000000"

# Built once: discovering every contract's exposures takes seconds, and every
# step here serves the same real, contract-declared map.
_TOPICS = build_projection_topic_map()


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Path]:
    """One temporary store for the key, its credential rows and the install identity."""
    db_path = tmp_path / "delegation.sqlite"
    monkeypatch.setattr(
        "omnimarket.inference.local_byok_credential_adapter.default_evidence_db_path",
        lambda: db_path,
    )
    monkeypatch.setattr(
        "omnimarket.local_deployment.tenant_identity.default_evidence_db_path",
        lambda: db_path,
    )
    # The provider's model list is a network read; this test stores no model.
    monkeypatch.setattr(
        "omnimarket.handlers.handler_model_keys.resolve_model",
        lambda *_args, **_kw: None,
    )
    reset_local_tenant_identity_cache()
    yield db_path
    reset_local_tenant_identity_cache()


def _secret(args: list[str], stdin: str | None = None) -> None:
    result = CliRunner().invoke(secret_group, args, input=stdin, catch_exceptions=False)
    assert result.exit_code == 0, result.output


def _install_tenant(db_path: Path) -> str:
    """The tenant the fold stamped on the credential rows, which the page reads as."""
    with sqlite3.connect(db_path) as conn:
        tenants = {
            row[0]
            for row in conn.execute(
                "SELECT DISTINCT tenant_id FROM tenant_inference_credentials"
            )
        }
    assert len(tenants) == 1, tenants
    return str(tenants.pop())


def _forms(value: str) -> list[str]:
    """The value as it could appear in a body: raw, base64 and URL-encoded."""
    raw = value.encode()
    return [
        value,
        base64.b64encode(raw).decode(),
        base64.urlsafe_b64encode(raw).decode(),
        quote(value, safe=""),
    ]


def _every_response(db_path: Path, tenant: str) -> dict[str, tuple[int, str]]:
    """Every body the local dashboard gives for this store, keyed by request."""
    source = SqliteTableRowSource(db_path)
    client = TestClient(
        create_dashboard_app(
            handler=HandlerProjectionRead(topic_map=_TOPICS, row_source=source),
            tenant=tenant,
            topic_map=_TOPICS,
            row_source=source,
        )
    )
    paths = ["/projections"]
    paths += [f"/projection/{quote(topic, safe='')}" for topic in _TOPICS]
    # F2: the error bodies.
    paths.append("/projection/onex.snapshot.projection.no-such-exposure.v1")
    paths.append(f"/projection/{quote(_CREDENTIALS, safe='')}?tenant={_OTHER_TENANT}")
    responses: dict[str, tuple[int, str]] = {}
    for path in paths:
        response = client.get(path)
        responses[path] = (response.status_code, response.text)
    return responses


def _assert_no_value_in(
    responses: dict[str, tuple[int, str]], values: list[str]
) -> None:
    leaks = [
        f"{path} (HTTP {status})"
        for path, (status, body) in responses.items()
        for value in values
        for form in _forms(value)
        if form in body
    ]
    assert leaks == [], f"a planted value is in these responses: {leaks}"


def _credentials_rows(responses: dict[str, tuple[int, str]]) -> str:
    status, body = responses[f"/projection/{quote(_CREDENTIALS, safe='')}"]
    assert status == 200, body
    return body


def _fingerprint(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()[:8]


def test_a_set_key_is_in_the_store_and_in_no_response(store: Path) -> None:
    _secret(["set", _REF], stdin=_FIRST)

    # F5: the instrument finds a value that is there.
    assert _FIRST.encode() in store.read_bytes()

    responses = _every_response(store, _install_tenant(store))
    # F1, F2, F3.
    _assert_no_value_in(responses, [_FIRST])
    # F5: the read is real, not an empty pass.
    assert len(responses) == len(_TOPICS) + 3
    assert _fingerprint(_FIRST) in _credentials_rows(responses)


def test_after_a_re_set_neither_key_is_in_any_response(store: Path) -> None:
    _secret(["set", _REF], stdin=_FIRST)
    _secret(["set", _REF, "--force"], stdin=_SECOND)

    assert _SECOND.encode() in store.read_bytes()

    responses = _every_response(store, _install_tenant(store))
    # F4: the replaced key is not reachable either.
    _assert_no_value_in(responses, [_FIRST, _SECOND])
    rows = _credentials_rows(responses)
    assert _fingerprint(_FIRST) in rows
    assert _fingerprint(_SECOND) in rows


def test_a_key_added_through_onex_models_add_is_in_no_response_and_no_log(
    store: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """OMN-20816: the dashboard now lists providers too, so ``GET /models`` is scanned.

    A key goes in only through ``onex models add`` (the dashboard takes none),
    so the key is planted there and replaced there. F6 the ``/models`` listing
    or the terminal's own output carries it; F7 anything logged while adding,
    listing or removing it does.
    """
    monkeypatch.setattr(
        "omnimarket.nodes.node_model_setup_effect.handlers.handler_model_setup.default_evidence_db_path",
        lambda: store,
    )
    # Amended 2026-12-06 (OMN-26620 Amendment 23, item 2): a NEW key that fails its
    # test is not saved, so the first add passes its test and is saved, and the
    # second (a re-add) fails and leaves the first key in place.
    calls: list[str] = []

    def pinned(backend_id: str, model: str | None = None) -> tuple[int, str, str]:
        calls.append(backend_id)
        if len(calls) > 1:
            return 1, "", "onex delegate failed: stubbed test delegation"
        receipt = store.parent / "runs" / "run-1" / "receipt.json"
        receipt.parent.mkdir(parents=True)
        receipt.write_text(
            json.dumps(
                {
                    "status": "success",
                    "backend_id": backend_id,
                    "model": "openai/stub-chat-model",
                    "endpoint": "https://provider.invalid/v1",
                }
            ),
            encoding="utf-8",
        )
        return 0, "{}", f"receipt: {receipt}"

    monkeypatch.setattr(
        "omnimarket.nodes.node_model_setup_effect.handlers.handler_model_setup.run_pinned_delegation",
        pinned,
    )
    monkeypatch.setattr(
        "omnimarket.handlers.routing.byok_model_discovery.get_models_json",
        lambda **_: {"data": [{"id": "openai/stub-chat-model"}]},
    )
    caplog.set_level("DEBUG")
    source = SqliteTableRowSource(store)
    client = TestClient(
        create_dashboard_app(
            handler=HandlerProjectionRead(topic_map=_TOPICS, row_source=source),
            tenant=None,
            topic_map=_TOPICS,
            row_source=source,
        )
    )
    seen: dict[str, tuple[int, str]] = {}
    for key in (_FIRST, _SECOND):
        added = CliRunner().invoke(
            models_group,
            ["add", "openrouter", "--model", "openai/stub-chat-model", "--json"],
            input=key,
        )
        seen[f"onex models add openrouter ({_fingerprint(key)})"] = (
            added.exit_code,
            added.output,
        )
        # The first add's test passes; the re-add's fails, so it exits 1.
        assert added.exit_code == (0 if key == _FIRST else 1), added.output
    assert len(calls) == 2  # both adds ran their test
    # F5: the store holds the saved (first) key. Read before the remove: once the row is
    # deleted its bytes may or may not survive in a freed page.
    assert _FIRST.encode() in store.read_bytes()
    listed = client.get("/models")
    seen["GET /models"] = (listed.status_code, listed.text)
    # Amended 2026-12-06 (OMN-26620 Amendment 23, item 2): the saved key's next test
    # fails, so it is no longer the last usable provider and may be removed.
    retest = CliRunner().invoke(models_group, ["test", "openrouter"])
    seen["onex models test openrouter"] = (retest.exit_code, retest.output)
    assert retest.exit_code == 1, retest.output
    removed = CliRunner().invoke(models_group, ["remove", "openrouter"])
    seen["onex models remove openrouter"] = (removed.exit_code, removed.output)
    assert removed.exit_code == 0, removed.output
    after = client.get("/models")
    seen["GET /models after remove"] = (after.status_code, after.text)

    # F5: the list read the stored row.
    assert '"openrouter"' in listed.text
    assert '"set_up":true' in listed.text
    # F6, and F1 to F4 over every exposure for the same store.
    _assert_no_value_in(seen, [_FIRST, _SECOND])
    _assert_no_value_in(
        _every_response(store, _install_tenant(store)), [_FIRST, _SECOND]
    )
    # F7: no form of either key in anything logged at DEBUG or above. The planted
    # control for this check is a path that logs the key (a mutation run).
    # Positive control: a value logged by the dashboard's own module is found by
    # the same capture and scan, so an empty capture cannot pass the check.
    logging.getLogger(create_dashboard_app.__module__).warning("control %s", _CONTROL)
    logged = "\n".join(record.getMessage() for record in caplog.records)
    assert _CONTROL in logged
    _assert_no_value_in({"log": (0, logged)}, [_FIRST, _SECOND])


def test_after_a_delete_no_key_is_in_any_response(store: Path) -> None:
    _secret(["set", _REF], stdin=_FIRST)
    _secret(["set", _REF, "--force"], stdin=_SECOND)
    _secret(["delete", _REF])

    responses = _every_response(store, _install_tenant(store))
    # F4.
    _assert_no_value_in(responses, [_FIRST, _SECOND])
    # The revoked rows are still served, so the read still had rows to scan.
    assert _fingerprint(_SECOND) in _credentials_rows(responses)
