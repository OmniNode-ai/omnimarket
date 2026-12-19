# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What one read process pays before its first answer, and what a point page weighs (OMN-27756).

Every ledger read verb starts one node read process. Its start cost the import of the whole SPI protocol
package (about a second under load) because the settings store module named a protocol it only annotates
with, and the handler parsed its contract once per setting it reads. A claims page carried every entity
twice (typed and as the verb line) though the verb prints only the lines, so a page held half the rows
the answer bound allows.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.models.work_ledger_query import (
    EnumWorkLedgerQueryKind,
    ModelWorkLedgerQueryRequest,
)
from tests.unit.nodes.node_work_ledger_query_effect.state_fixtures import (
    CORRELATION,
    FakeStateReader,
    claim_entity,
    hold_entity,
    msg_entity,
    node,
    request,
    ruling_entity,
)

pytestmark = pytest.mark.unit

K = EnumWorkLedgerQueryKind


def _imported_after(code: str) -> set[str]:
    """The module names a fresh interpreter holds after ``code`` ran."""
    done = subprocess.run(
        [
            sys.executable,
            "-c",
            f"import sys\nsys.path[:0] = {sys.path!r}\n{code}\nprint('\\n'.join(sys.modules))",
        ],
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
    )
    return set(done.stdout.splitlines())


def test_resolving_no_declared_store_does_not_import_the_spi_protocol_package() -> None:
    held = _imported_after(
        "import sys\n"
        "from omnimarket.handlers.overlay_store.declared_source import resolve_declared_overlay_store\n"
        "assert resolve_declared_overlay_store({}, bootstrap_overlay=False) is None\n"
    )
    assert "omnibase_spi.protocols" not in held


def test_building_the_read_handler_does_not_import_the_spi_protocol_package() -> None:
    held = _imported_after(
        "import sys\n"
        "from tests.unit.nodes.node_work_ledger_query_effect.state_fixtures import FakeStateReader, node\n"
        "node(FakeStateReader(()))\n"
    )
    assert "omnibase_spi.protocols" not in held


def test_the_handler_parses_its_contract_once_however_many_settings_it_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real = yaml.safe_load
    contract_parses: list[int] = []

    def counting(stream: Any) -> Any:
        document = real(stream)
        if isinstance(document, dict) and "work_ledger_query" in document:
            contract_parses.append(1)
        return document

    from omnimarket.nodes.node_work_ledger_query_effect.handlers import (
        work_ledger_contract,
    )

    work_ledger_contract._parsed.cache_clear()
    monkeypatch.setattr(yaml, "safe_load", counting)
    node(FakeStateReader(()))
    assert len(contract_parses) == 1


def test_a_changed_contract_file_is_read_again(tmp_path: Path) -> None:
    from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_contract import (
        read_contract,
    )

    path = tmp_path / "contract.yaml"
    path.write_text("work_ledger_query: {a: 1}\n", encoding="utf-8")
    assert read_contract(path)["work_ledger_query"] == {"a": 1}
    path.write_text("work_ledger_query: {a: 2, b: 3}\n", encoding="utf-8")
    assert read_contract(path)["work_ledger_query"] == {"a": 2, "b": 3}


def _page(kind: K, **fields: object):
    entities = {
        K.HOLDS: (hold_entity(),),
        K.INBOX: (hold_entity(), msg_entity()),
        K.OPEN_CLAIMS: (claim_entity(),),
        K.OPEN_RULINGS: (ruling_entity(),),
    }[kind]
    extras: dict[str, object] = {}
    if kind is K.INBOX:
        extras = {"lanes": ("lane-x",)}
    if kind is K.OPEN_RULINGS:
        extras = {"ticket": "OMN-19609"}
    return node(FakeStateReader(entities)).handle(request(kind, **extras, **fields))


@pytest.mark.parametrize(
    "kind", [K.HOLDS, K.INBOX, K.OPEN_CLAIMS, K.OPEN_RULINGS], ids=lambda k: k.value
)
def test_a_lines_only_point_page_carries_the_same_lines_without_the_typed_sections(
    kind: K,
) -> None:
    whole = _page(kind)
    lean = _page(kind, lines_only=True)
    assert lean.status == "ok"
    assert lean.lines == whole.lines
    assert lean.matched == whole.matched
    assert lean.open_claims == ()
    assert lean.holds == ()
    assert lean.inbox == ()
    assert len(lean.model_dump_json()) <= len(whole.model_dump_json())


def test_a_lines_only_claims_page_weighs_under_two_thirds_of_the_whole_page() -> None:
    whole = _page(K.OPEN_CLAIMS)
    lean = _page(K.OPEN_CLAIMS, lines_only=True)
    assert len(lean.model_dump_json()) * 3 < len(whole.model_dump_json()) * 2


def test_lines_only_is_still_refused_on_a_query_that_has_no_lines() -> None:
    with pytest.raises(ValueError, match="lines_only"):
        ModelWorkLedgerQueryRequest.model_validate(
            {
                "correlation_id": CORRELATION,
                "query": "newest-per-lane",
                "lines_only": True,
            }
        )
