# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-19546: contracts/OMN-19546.yaml declares the four live criteria and pins each by hash.

This change delivers none of them: it makes the generated event-chain CI job run on a
dev push. One hosted item pins AC1 to AC4 at their live hash, so the criteria-drift
check sees every live criterion bound, and proves no delivery. The contract also
carries the item for the dev-push admission itself, which binds no criterion.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.occ_contract_pin import criterion_hash

pytestmark = pytest.mark.unit

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-19546.yaml"
CI = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "ci.yml"
PIN_ITEM = "dod-omn19546-ac1-ac4-pinned-not-delivered"
ADMISSION_ITEM = "dod-omn19546-event-chain-gate-runs-on-dev-push"
LIVE = {
    "AC1": "b1c879f7480a963deeac92e187a8d0eed5084a3a88e313c8820dd68752f97a52",
    "AC2": "cfe598409237215a90dab01f975edd3d4586676d4176fa69d86c8a24bb8fc158",
    "AC3": "d8bde53a25a864fb39b059373906475f7b9a14bdee86657626e640df74569f75",
    "AC4": "60d91c640f6b5a36563da36a379078de997b41303167f6a3465b1bb77eae390b",
}


def _contract() -> dict[str, Any]:
    data = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _statements() -> dict[str, str]:
    return {
        a["id"]: str(a["statement"])
        for r in _contract()["requirements"]
        for a in r.get("acceptance", [])
    }


def test_contract_declares_exactly_the_live_labels() -> None:
    assert set(_statements()) == set(LIVE)


@pytest.mark.parametrize("label", sorted(LIVE))
def test_each_statement_hashes_to_its_live_pin(label: str) -> None:
    assert criterion_hash(_statements()[label]) == LIVE[label]


@pytest.mark.parametrize("label", sorted(LIVE))
def test_each_label_has_one_record_at_its_live_hash(label: str) -> None:
    records = [
        r
        for r in _contract()["context"]["ac_binding_provenance"][PIN_ITEM]
        if r["label"] == label
    ]
    assert len(records) == 1
    assert records[0]["criterion_hash"] == LIVE[label]
    assert records[0]["accepted_by"] != records[0]["proposed_by"]


def test_the_pin_item_is_hosted_and_binds_every_label() -> None:
    item = next(i for i in _contract()["dod_evidence"] if i["id"] == PIN_ITEM)
    assert item["binds_ac"] == list(LIVE)
    assert item.get("execution_scope") != "local_done_gate"


def test_the_admission_item_binds_no_criterion() -> None:
    item = next(i for i in _contract()["dod_evidence"] if i["id"] == ADMISSION_ITEM)
    assert not item.get("binds_ac")


def test_no_item_other_than_the_pin_item_binds_a_criterion() -> None:
    for item in _contract()["dod_evidence"]:
        if item["id"] != PIN_ITEM:
            assert not item.get("binds_ac"), item["id"]


def test_the_pin_reads_the_dev_push_admission_it_rides_with() -> None:
    # The repo-evidence merge-base run lays this test file and the cited contract
    # over the base, so a test reading only the contract passes there and is refused
    # as always-pass. ci.yml is not laid over: at the base its event-chain-generation
    # condition still excludes a dev push, so this fails there.
    jobs = yaml.safe_load(CI.read_text(encoding="utf-8"))["jobs"]
    job = jobs["event-chain-generation"]
    assert "refs/heads/dev" not in str(job["if"])
