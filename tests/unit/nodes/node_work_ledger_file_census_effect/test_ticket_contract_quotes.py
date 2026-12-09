# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A ticket contract that quotes the ledger path in its criteria is no reader (OMN-22917).

``contracts/OMN-*.yaml`` carries a ticket's acceptance text and its falsifier commands verbatim, so a
criterion that names the ledger path variable is a quotation of the ticket, not code that opens the
file. The census must print no hit for such a contract and the ratchet table must hold no row for one.
The positive controls prove the same line still counts in any other yaml file.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_work_ledger_file_census_effect import runtime_file_census
from omnimarket.nodes.node_work_ledger_file_census_effect.handlers.classify import (
    executable_hits,
)

from .support import overlay

pytestmark = pytest.mark.unit

_REPO_ROOT = Path(__file__).resolve().parents[4]
_RATCHET = (
    _REPO_ROOT / "src/omnimarket/nodes/node_work_ledger_file_census_effect/ratchet.yaml"
)
# The variable is read from the overlay, so this file holds no mention of it for the census to count.
_QUOTE = (
    f"    statement: 'AC9: with {overlay().path_variables[0]} unset, the pack reads rows "
    "from the projection'\n"
)


def test_ticket_contract_quote_is_no_hit() -> None:
    assert executable_hits("contracts/OMN-21099.yaml", _QUOTE, overlay()) == ()


def test_same_line_in_another_yaml_still_counts() -> None:
    hits = executable_hits("config/lane.yaml", _QUOTE, overlay())
    assert [hit.line for hit in hits] == [1]


def test_nested_contracts_directory_is_not_a_ticket_contract() -> None:
    hits = executable_hits("src/x/contracts/OMN-1.yaml", _QUOTE, overlay())
    assert [hit.line for hit in hits] == [1]


def test_ratchet_table_holds_no_ticket_contract_row() -> None:
    table = yaml.safe_load(_RATCHET.read_text(encoding="utf-8"))
    rows = [
        (repo, path)
        for repo, files in table["files"].items()
        for path in files
        if path.startswith("contracts/OMN-")
    ]
    assert rows == []
    for repo, files in table["files"].items():
        assert table["ratchet"][repo] == len(files), repo


def test_census_prints_no_hit_for_a_ticket_contract(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code = runtime_file_census.main(
        [
            "--packaged-overlay",
            "--ratchet-file",
            str(_RATCHET),
            "--repos",
            "omnimarket",
            "--directory",
            f"omnimarket={_REPO_ROOT}",
            "--per-file",
            "--verbose",
        ],
        environ={"ONEX_LEDGER_CENSUS_ROOT": str(_REPO_ROOT)},
    )
    out = capsys.readouterr().out
    hit_paths = {
        line.split()[1].rsplit(":", 1)[0]
        for line in out.splitlines()
        if line.startswith(("  reader ", "  writer "))
    }
    assert code == 0
    assert hit_paths, "positive control: the census run must print some hit"
    assert not {p for p in hit_paths if p.startswith("contracts/OMN-")}
