# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-25483: handler exports, terminal SINK declarations and URL config bindings.

The handlers of both work ledger graph nodes must be imported from their node
packages, both result topics must be declared externally consumed, and the two
URL config keys must resolve through the packaged contract instead of raw
``os.environ`` reads in the handlers.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.models.work_ledger_graph.model_work_ledger_similarity import (
    ModelLedgerSimilarityIndexRequest,
)

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[4]
COMPUTE_CONTRACT = (
    REPO_ROOT
    / "src"
    / "omnimarket"
    / "nodes"
    / "node_work_ledger_graph_compute"
    / "contract.yaml"
)
QUERY_CONTRACT = (
    REPO_ROOT
    / "src"
    / "omnimarket"
    / "nodes"
    / "node_work_ledger_graph_query_effect"
    / "contract.yaml"
)
COMPUTE_TERMINAL = "onex.evt.omnimarket.work-ledger-graph-computed.v1"
QUERY_TERMINAL = "onex.evt.omnimarket.work-ledger-graph-query-completed.v1"
STAMP = "2026-11-17T10:00:00Z"
BEFORE = "2026-11-18T00:00:00Z"


def _contract(path: Path) -> dict[str, Any]:
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(document, dict), path
    return document


def _bind_contract_config(
    monkeypatch: pytest.MonkeyPatch, section: dict[str, Any]
) -> None:
    """Serve ``section`` as the packaged contract's config to the resolver."""
    from omnimarket.nodes.node_work_ledger_graph_query_effect.handlers import (
        work_ledger_graph_config,
    )

    monkeypatch.setattr(
        work_ledger_graph_config,
        "load_packaged_contract_section",
        lambda _node_name, _name: section,
    )


def test_node_packages_export_their_handlers() -> None:
    from omnimarket.nodes.node_work_ledger_graph_compute import (
        HandlerWorkLedgerGraph,
    )
    from omnimarket.nodes.node_work_ledger_graph_compute.handlers import (
        HandlerWorkLedgerGraph as HandlerViaComputeHandlers,
    )
    from omnimarket.nodes.node_work_ledger_graph_query_effect import (
        HandlerWorkLedgerGraphQuery,
    )
    from omnimarket.nodes.node_work_ledger_graph_query_effect.handlers import (
        HandlerWorkLedgerGraphQuery as HandlerViaQueryHandlers,
    )

    assert HandlerViaComputeHandlers is HandlerWorkLedgerGraph
    assert HandlerViaQueryHandlers is HandlerWorkLedgerGraphQuery


def test_contracts_declare_the_result_topics_externally_consumed() -> None:
    compute = _contract(COMPUTE_CONTRACT)
    assert compute["event_bus"]["publish_topics"] == [COMPUTE_TERMINAL]
    assert compute["externally_consumed_topics"] == [COMPUTE_TERMINAL]
    query = _contract(QUERY_CONTRACT)
    assert query["event_bus"]["publish_topics"] == [QUERY_TERMINAL]
    assert query["externally_consumed_topics"] == [QUERY_TERMINAL]


def test_query_contract_binds_the_url_config_to_env_defaults() -> None:
    config = _contract(QUERY_CONTRACT)["config"]
    assert config["LLM_EMBEDDING_URL"]["default"] == "${env.LLM_EMBEDDING_URL}"
    assert (
        config["OMNINODE_INTERNAL_DB_URL"]["default"]
        == "${env.OMNINODE_INTERNAL_DB_URL}"
    )


def test_packaged_contract_loader_serves_the_url_defaults() -> None:
    from omnimarket.handlers.handler_packaged_contract_loader import (
        load_packaged_contract_section,
    )

    config = load_packaged_contract_section(
        "node_work_ledger_graph_query_effect", "config"
    )
    assert isinstance(config, dict)
    assert config["LLM_EMBEDDING_URL"]["default"] == "${env.LLM_EMBEDDING_URL}"
    assert (
        config["OMNINODE_INTERNAL_DB_URL"]["default"]
        == "${env.OMNINODE_INTERNAL_DB_URL}"
    )


def test_resolver_resolves_through_the_contract_not_the_env_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The truth lives in env names that exist only in the monkeypatched
    # contract; the real names hold decoys a hardcoded env read would return.
    _bind_contract_config(
        monkeypatch,
        {
            "LLM_EMBEDDING_URL": {"default": "${env.WL_BINDING_TEST_EMBEDDING_URL}"},
            "OMNINODE_INTERNAL_DB_URL": {"default": "${env.WL_BINDING_TEST_DB_URL}"},
        },
    )
    monkeypatch.setenv("LLM_EMBEDDING_URL", "http://127.0.0.1:9999")
    monkeypatch.setenv("OMNINODE_INTERNAL_DB_URL", "postgresql://decoy@127.0.0.1/db")
    monkeypatch.setenv("WL_BINDING_TEST_EMBEDDING_URL", "http://127.0.0.1:9111")
    monkeypatch.setenv(
        "WL_BINDING_TEST_DB_URL", "postgresql://contract@127.0.0.1/ledger"
    )

    from omnimarket.nodes.node_work_ledger_graph_query_effect.handlers import (
        work_ledger_graph_config,
    )

    assert work_ledger_graph_config.embedding_base_url() == "http://127.0.0.1:9111"
    assert (
        work_ledger_graph_config.internal_db_url()
        == "postgresql://contract@127.0.0.1/ledger"
    )


def test_embedding_base_url_comes_from_the_contract(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnimarket.nodes.node_work_ledger_graph_query_effect.handlers import (
        work_ledger_similarity,
    )

    _bind_contract_config(
        monkeypatch,
        {"LLM_EMBEDDING_URL": {"default": "${env.WL_BINDING_TEST_EMBEDDING_URL}"}},
    )
    monkeypatch.setenv("LLM_EMBEDDING_URL", "http://127.0.0.1:9999")
    monkeypatch.setenv("WL_BINDING_TEST_EMBEDDING_URL", "http://127.0.0.1:9111")

    assert work_ledger_similarity._local_base_url() == "http://127.0.0.1:9111/v1"


def test_embedding_restriction_and_redaction_survive_the_contract_binding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnimarket.nodes.node_work_ledger_graph_query_effect.handlers import (
        work_ledger_similarity,
    )

    _bind_contract_config(
        monkeypatch,
        {"LLM_EMBEDDING_URL": {"default": "${env.WL_BINDING_TEST_EMBEDDING_URL}"}},
    )
    monkeypatch.setenv("WL_BINDING_TEST_EMBEDDING_URL", "https://api.example.com/v1")

    with pytest.raises(ValueError, match="configured local IP URL") as excinfo:
        work_ledger_similarity._local_base_url()
    assert "api.example.com" not in str(excinfo.value)


def test_projection_read_page_binds_the_db_url_through_the_contract(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnimarket.nodes.node_work_ledger_graph_query_effect.handlers import (
        work_ledger_similarity_projection as projection,
    )

    captured: dict[str, str] = {}

    class _FakeCursor:
        def __enter__(self) -> _FakeCursor:
            return self

        def __exit__(self, *exc: object) -> bool:
            return False

        def execute(self, *_args: object) -> None:
            return None

        def fetchall(self) -> list[tuple[str, ...]]:
            return []

    class _FakeConnection:
        def __init__(self, dsn: str) -> None:
            captured["dsn"] = dsn

        def close(self) -> None:
            return None

        def __enter__(self) -> _FakeConnection:
            return self

        def __exit__(self, *exc: object) -> bool:
            return False

        def cursor(self) -> _FakeCursor:
            return _FakeCursor()

    monkeypatch.setattr(projection, "connect_read_only", _FakeConnection)
    _bind_contract_config(
        monkeypatch,
        {"OMNINODE_INTERNAL_DB_URL": {"default": "${env.WL_BINDING_TEST_DB_URL}"}},
    )
    monkeypatch.setenv("OMNINODE_INTERNAL_DB_URL", "postgresql://decoy@127.0.0.1/db")
    monkeypatch.setenv(
        "WL_BINDING_TEST_DB_URL", "postgresql://contract@127.0.0.1/ledger"
    )
    request = ModelLedgerSimilarityIndexRequest.model_validate(
        {"ledger_id": "rolling", "projection": {"since": STAMP, "until": BEFORE}}
    )

    rows, cursor = projection.read_page(request)

    assert captured["dsn"] == "postgresql://contract@127.0.0.1/ledger"
    assert rows == ()
    assert cursor is None


def test_missing_contract_entry_fails_closed_and_redacted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnimarket.nodes.node_work_ledger_graph_query_effect.handlers import (
        work_ledger_graph_config,
    )

    monkeypatch.setenv("LLM_EMBEDDING_URL", "http://127.0.0.1:9999")

    # No config section at all: the loader's KeyError becomes a typed refusal.
    def _no_section(node_name: str, section: str) -> object:
        raise KeyError(section)

    monkeypatch.setattr(
        work_ledger_graph_config, "load_packaged_contract_section", _no_section
    )
    with pytest.raises(ValueError, match="config"):
        work_ledger_graph_config.embedding_base_url()

    # A config section without the key names the key and nothing else.
    monkeypatch.setattr(
        work_ledger_graph_config,
        "load_packaged_contract_section",
        lambda _node_name, _section: {},
    )
    with pytest.raises(ValueError, match="LLM_EMBEDDING_URL") as excinfo:
        work_ledger_graph_config.embedding_base_url()
    assert "127.0.0.1:9999" not in str(excinfo.value)
    assert "://" not in str(excinfo.value)


def test_unbound_contract_default_fails_closed_on_the_env_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnimarket.nodes.node_work_ledger_graph_query_effect.handlers import (
        work_ledger_graph_config,
    )

    _bind_contract_config(
        monkeypatch,
        {
            "OMNINODE_INTERNAL_DB_URL": {
                "default": "${env.WL_BINDING_TEST_UNSET_DB_URL}"
            }
        },
    )
    monkeypatch.delenv("WL_BINDING_TEST_UNSET_DB_URL", raising=False)
    monkeypatch.setenv("OMNINODE_INTERNAL_DB_URL", "postgresql://decoy@127.0.0.1/db")

    with pytest.raises(ValueError, match="OMNINODE_INTERNAL_DB_URL") as excinfo:
        work_ledger_graph_config.internal_db_url()
    assert "postgresql://decoy@127.0.0.1/db" not in str(excinfo.value)
    assert "decoy" not in str(excinfo.value)
