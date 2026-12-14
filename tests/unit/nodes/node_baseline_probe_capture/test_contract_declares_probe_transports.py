"""The baseline probe node declares the transports its probes use (OMN-25070).

The imperative contract guard refuses a handler that calls a transport its
contract does not declare. The probes call HTTP (kafka_topics, linear_tickets,
system_health) and DATABASE (db_row_counts); the contract's ``transport_type``
names them in the guard's vocabulary, so the renamed node needs no allowlist
entry.
"""

from __future__ import annotations

from pathlib import Path

import yaml

_NODE = (
    Path(__file__).resolve().parents[4]
    / "src"
    / "omnimarket"
    / "nodes"
    / "node_baseline_probe_capture"
)


def test_contract_declares_http_and_database_transports() -> None:
    contract = yaml.safe_load((_NODE / "contract.yaml").read_text())
    declared = contract["metadata"]["transport_type"]
    declared = declared if isinstance(declared, list) else [declared]
    assert {"http", "database"} <= {str(t).lower() for t in declared}


def test_allowlist_carries_no_entry_for_the_renamed_node() -> None:
    allowlist = (
        Path(__file__).resolve().parents[4] / "imperative-contract-allowlist.yaml"
    )
    assert "node_baseline_probe_capture" not in allowlist.read_text()
