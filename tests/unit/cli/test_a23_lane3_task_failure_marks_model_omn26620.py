# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23, item 3 (AC115): a refused task marks its model.

``record_task_failure`` writes a failed model test through the same record the
``t`` key writes (``model_tests.json``), so the pages and routing agree at once.

Failure modes:
  M3a  nothing is recorded, so the page still says "ready" for a model whose key
       the provider just refused.
  M3b  only the model's own record is written, so routing (which reads the
       provider's record) still tries the refused key.
  M3c  a second model of the key is marked because the first one failed.
  M3d  a provider that is not set up gets a record.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.inference.local_byok_credential_adapter import (
    local_byok_key_test_failed,
    local_model_tests_path,
    register_local_byok_credential,
)
from omnimarket.nodes.node_model_setup_effect.handlers.handler_model_setup import (
    HandlerModelSetup,
)
from omnimarket.nodes.node_model_setup_effect.models.model_model_setup_request import (
    ModelModelSetupRequest,
)
from omnimarket.nodes.node_model_setup_effect.models.model_model_setup_result import (
    ModelModelStatus,
)
from omnimarket.nodes.node_onex_setup_effect.cli_config_page import _cause

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _own_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The suite's shared secret-store folder also holds model_tests.json, which
    every test would read; this test has a folder of its own."""
    monkeypatch.setattr(
        "omnimarket.inference.local_byok_credential_adapter.default_evidence_db_path",
        lambda: tmp_path / "store" / "delegation.sqlite",
    )


FIRST, SECOND = "aion-labs/aion-3.0", "google/gemini-3-flash"
KEY_WORDS = "The key was refused."
SERVER_WORDS = "onex could not connect to the server."


def _status(handler: HandlerModelSetup, provider: str) -> ModelModelStatus:
    rows = handler.handle(ModelModelSetupRequest(operation="status")).providers
    return next(row for row in rows if row.provider == provider)


@pytest.fixture
def keyed() -> HandlerModelSetup:
    register_local_byok_credential(
        "openrouter", "sk-or-v1-" + "k" * 48, models=(FIRST, SECOND)
    )
    return HandlerModelSetup()


def test_a_refused_key_is_recorded_where_the_pages_and_routing_read(
    keyed: HandlerModelSetup,
) -> None:
    result = keyed.record_task_failure("openrouter", FIRST, KEY_WORDS)
    assert result is not None
    assert result.status == "failed"
    assert result.reason == KEY_WORDS
    row = _status(keyed, "openrouter")
    own = {test.model: test for test in row.model_tests}
    assert own[FIRST].status == "failed"  # M3a: the page's own-model record
    assert row.last_test is not None
    assert row.last_test.status == "failed"
    assert local_byok_key_test_failed("openrouter")  # routing's reader
    assert SECOND not in own  # M3c
    assert _cause(KEY_WORDS) == "key"  # the Providers page says "key refused"
    assert _cause(SERVER_WORDS) == "unreached"


def test_a_model_after_the_first_keeps_the_providers_own_record(
    keyed: HandlerModelSetup,
) -> None:
    keyed.record_task_failure("openrouter", SECOND, SERVER_WORDS)
    row = _status(keyed, "openrouter")
    assert {t.model for t in row.model_tests} == {SECOND}
    assert row.last_test is None  # the provider-level record is the first model's
    assert not local_byok_key_test_failed("openrouter")


def test_a_provider_that_is_not_set_up_gets_no_record() -> None:
    assert (
        HandlerModelSetup().record_task_failure("openrouter", FIRST, KEY_WORDS) is None
    )
    assert not local_model_tests_path().exists()  # M3d


def test_a_local_server_model_is_marked_on_its_own_backend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entry = {
        "backend_id": "local-url-test",
        "model_name": "qwen3-coder-30b",
        "endpoint_url": "http://127.0.0.1:8000/v1/chat/completions",
    }
    handler = HandlerModelSetup()
    monkeypatch.setattr(handler, "_local_url_entries", lambda: [entry])
    monkeypatch.setattr(handler, "backend_for_first_local", lambda: "local-url-test")
    done = handler.record_task_failure(
        "local", "qwen3-coder-30b", SERVER_WORDS, server_url="http://127.0.0.1:8000"
    )
    assert done is not None
    assert done.backend_id == "local-url-test"
    recorded = handler._read_results()
    assert recorded["local:local-url-test"]["status"] == "failed"
    assert recorded["local"]["status"] == "failed"  # it is the first local model
    other = handler.record_task_failure(
        "local", "qwen3-coder-30b", SERVER_WORDS, server_url="http://127.0.0.1:9999"
    )
    assert other is None  # a model on a different server is not this one
