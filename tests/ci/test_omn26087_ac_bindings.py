"""The contract of OMN-26087 binds the live criterion AC3 as delivered by the inventory run.

This change ships the lab stack reaper node, not the frozen-repo inventory, so it
delivers none of AC1 to AC3 of the ticket. AC1 and AC2 are bound by the node's
own items; AC3 is pinned by one item whose description names what delivers it.
"""

from __future__ import annotations

import copy
import importlib
from pathlib import Path

import yaml

from omnimarket.nodes.node_dod_verify.services.criteria_drift import (
    compare_criteria,
    extract_criteria_pins,
)

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-26087.yaml"
# The live acceptance-criteria block of the ticket, line for line.
LIVE = """## Acceptance criteria

- [ ] AC1: the lane report lists every live item found, each classed (a) live with no replacement, (b) replacement built in omnimarket or core but not running, or (c) replaced and running so the old copy can go now, with the file path or unit name and the host that read it -- falsifier: grep -c '^(a)|^(b)|^(c)' on the report returns 0, or one of the 15 Mac plists named in the brief's step 1 text is missing from the report
- [ ] AC2: the report names the top 10 dead items by size, each with its path and size in bytes read on h101 -- falsifier: wc -l over the report's dead-items table shows fewer than 10 rows, or a size read by du or stat on h101 differs from the reported one
- [ ] AC3: the lane ran one combined search per repository on h101 and none on the operator Mac -- falsifier: the lane's remote-lane receipt shows a host other than h101, or the Mac process table during the run shows a git grep or ripgrep process with omnimarket as its directory
"""
DELIVERER = "frozen-repo inventory run"


def _contract() -> dict:
    return yaml.safe_load(CONTRACT.read_text())


def _drift(contract: dict) -> list[str]:
    pins = extract_criteria_pins(contract, contract.get("dod_evidence") or [])
    assert pins is not None
    found = compare_criteria(pins, "OMN-26087", LIVE)[0]
    return [f"{d.kind.value}:{d.label}" for d in found]


def _pin(contract: dict) -> dict:
    return next(i for i in contract["dod_evidence"] if i["id"].endswith("-ac3-pinned"))


def test_no_live_criterion_is_left_unbound() -> None:
    assert _drift(_contract()) == []


def test_control_an_unbound_ac3_is_reported_as_added() -> None:
    contract = copy.deepcopy(_contract())
    _pin(contract)["binds_ac"] = []
    for req in contract["requirements"]:
        req["acceptance"] = [a for a in req["acceptance"] if a["id"] != "AC3"]
    assert _drift(contract) == ["added:AC3"]


def test_the_pin_binds_ac3_and_names_what_delivers_it() -> None:
    item = _pin(_contract())
    assert item["binds_ac"] == ["AC3"]
    assert DELIVERER in item["description"]
    assert item.get("execution_scope") != "local_done_gate"


def test_the_criterion_lines_are_the_live_text() -> None:
    contract = _contract()
    statements = {
        a["id"]: a["statement"]
        for r in contract["requirements"]
        for a in r["acceptance"]
    }
    live = {
        line[len("- [ ] ") :].split(":")[0]: line[len("- [ ] ") :]
        for line in LIVE.splitlines()
        if line.startswith("- [ ] ")
    }
    assert set(statements) <= set(live)
    for label, text in statements.items():
        assert text == live[label]


def test_the_pins_sit_beside_the_delivered_node() -> None:
    """The pins are bound only on a tree that carries the node this change ships."""
    node = importlib.import_module("omnimarket.nodes.node_lab_stack_reaper_effect")
    assert (Path(node.__file__).parent / "contract.yaml").is_file()
