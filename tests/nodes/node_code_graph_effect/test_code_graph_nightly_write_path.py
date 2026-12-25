# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The nightly's writing run on a host that holds no clone of one listed repository.

The nightly writes each repository's version after it reads the repositories. A listed repository
with no clone is skipped and the run finishes; a contract entry that names no operation still
yields a handler row whose operation is not empty, so the build raises no ValidationError.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

import pytest

from omnimarket.models.model_code_graph import ModelCodeGraphCommand
from omnimarket.models.model_reading import EnumReadingVerdict
from omnimarket.nodes.node_code_graph_effect.adapters.version_stores import (
    InMemoryVersionStore,
)
from omnimarket.nodes.node_code_graph_effect.handlers.code_graph_handlers import (
    handler_rows_of,
)
from omnimarket.nodes.node_code_graph_effect.handlers.code_graph_run import (
    CodeGraphRun,
)
from omnimarket.nodes.node_code_graph_effect.handlers.graph_compute import GraphRules
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    InMemoryLedger,
)
from tests.nodes.node_code_graph_effect.code_graph_support import (
    APP,
    HOST,
    RUN_AT,
    overlay,
    source,
)

pytestmark = pytest.mark.unit

GONE = "example_gone"
NO_OPERATION_CONTRACT = (
    "name: node_b\n"
    "node_type: EFFECT_GENERIC\n"
    "handler_routing:\n"
    "  handlers:\n"
    "    - handler:\n"
    "        module: example_app.nodes.node_a.handler\n"
    "        name: Handler\n"
    "    - handler:\n"
    "        module: example_app.nodes.node_a.handler\n"
)


def _repos(*names: str) -> list[dict[str, str]]:
    return [{"name": name, "ref": "origin/main"} for name in names]


def _nightly(
    tmp_path: Path, files: Mapping[str, str], *repos: str
) -> tuple[CodeGraphRun, InMemoryVersionStore]:
    store = InMemoryVersionStore(3)
    document = overlay(repos=_repos(*repos))
    git = source("git", tmp_path, files)
    return (
        CodeGraphRun(
            overlay=document,
            host=HOST,
            source=git,
            appender=InMemoryLedger(),
            clock=lambda: RUN_AT,
            version_writer=store,
            commit_clock=None,
        ),
        store,
    )


def test_code_graph_nightly_skip_no_clone(tmp_path: Path) -> None:
    handler, store = _nightly(tmp_path, APP, "example_core", "example_app", GONE)
    result = handler.handle(
        ModelCodeGraphCommand(correlation_id="nightly-skip", write=True)
    )
    assert result.status == "completed", result.failure
    assert result.failure is None
    assert result.verdict is EnumReadingVerdict.WORKING, result.reasons
    assert result.skipped == (GONE,)
    assert result.memgraph == "written:2-already-written:0"
    assert store.newest(GONE) is None
    assert store.newest("example_app") is not None


def test_handler_row_operation_of_an_entry_that_names_none_is_not_empty(
    tmp_path: Path,
) -> None:
    files = {**APP, "src/example_app/nodes/node_b/contract.yaml": NO_OPERATION_CONTRACT}
    rules = GraphRules(roots=overlay().graph_roots)
    rows = handler_rows_of(files, rules, (), "a" * 40)
    assert len(rows) == 2
    assert all(row.operation.strip() for row in rows)
    assert len({row.operation for row in rows}) == 2


def test_handler_row_operation_empty_in_a_nightly_write_raises_no_validation_error(
    tmp_path: Path,
) -> None:
    files = {**APP, "src/example_app/nodes/node_b/contract.yaml": NO_OPERATION_CONTRACT}
    handler, store = _nightly(tmp_path, files, "example_core", "example_app", GONE)
    result = handler.handle(
        ModelCodeGraphCommand(correlation_id="nightly-row", write=True)
    )
    assert result.status == "completed", result.failure
    assert result.memgraph == "written:2-already-written:0"
    version = store.newest("example_app")
    assert version is not None
    assert all(row.operation for row in version.handler_rows)
