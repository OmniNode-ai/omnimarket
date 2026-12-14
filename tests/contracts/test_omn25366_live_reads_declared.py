"""OMN-25366 declares one local-Done-gate live read per acceptance criterion.

The four criteria (current-sprint resolver, landing order, fill order, sprint roll)
are proved by pytest falsifiers that exist only once the sprint nodes are built. The
hosted verifier cannot run them, and a local_done_gate item may not bind a criterion
(OMN-22403), so the contract carries each live read as an unbound local_done_gate item
and this hosted shape test carries the binding: it fails on omnimarket dev, where the
contract does not exist, and passes when every criterion has its live read.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

_CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-25366.yaml"
_FALSIFIERS = {
    "AC1": "tests/unit/nodes/node_current_sprint_resolver_compute",
    "AC2": "tests/unit/nodes/node_pr_landing_decision_compute/test_sprint_first_order.py",
    "AC3": "tests/unit/nodes/node_lab_fill_plan_compute/test_sprint_first_order.py",
    "AC4": "tests/unit/nodes/node_sprint_roll_compute",
}


def _items() -> dict[str, dict]:
    document = yaml.safe_load(_CONTRACT.read_text(encoding="utf-8"))
    return {item["id"]: item for item in document["dod_evidence"]}


def _live_reads() -> dict[str, dict]:
    return {
        item_id: item
        for item_id, item in _items().items()
        if item.get("execution_scope") == "local_done_gate"
        and item_id.endswith("-live")
    }


def test_every_criterion_has_exactly_one_live_read_naming_its_falsifier() -> None:
    reads = _live_reads()
    for label, path in _FALSIFIERS.items():
        matching = [
            item_id
            for item_id, item in reads.items()
            if item_id.startswith(f"dod-omn25366-{label.lower()}-")
            and any(path in check["check_value"] for check in item["checks"])
        ]
        assert len(matching) == 1, f"{label}: live reads {matching}"


def test_no_live_read_binds_a_criterion() -> None:
    reads = _live_reads()
    assert len(reads) == len(_FALSIFIERS)
    for item_id, item in reads.items():
        assert not item.get("binds_ac"), item_id


def test_the_hosted_item_binds_all_four_criteria_and_is_not_a_live_read() -> None:
    item = _items()["dod-omn25366-live-reads-declared"]
    assert item.get("execution_scope") != "local_done_gate"
    assert set(item["binds_ac"]) == set(_FALSIFIERS)


def test_the_contract_ticket_is_found_by_the_merged_pr_ticket_token() -> None:
    """The contract's ticket id is the token the merged-PR lookup matches (the product change)."""
    from omnimarket.nodes.node_dod_verify.handlers.ticket_lookup import (
        ticket_token_pattern,
    )

    ticket_id = yaml.safe_load(_CONTRACT.read_text(encoding="utf-8"))["ticket_id"]
    pattern = ticket_token_pattern(ticket_id)
    assert pattern.search(f"{ticket_id}: sprint first")
    assert not pattern.search(f"{ticket_id}0: other ticket")
