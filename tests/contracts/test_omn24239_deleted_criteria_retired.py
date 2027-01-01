"""OMN-24239 retires the bindings of criteria its ticket no longer carries.

The ticket carries AC1 to AC4. The contract claimed AC5 to AC8 for the bus-outbox
settle node, so dod-verify reports CRITERIA_DRIFT until each claim is retired with
a typed supersedes_ac_binding entry.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

_CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-24239.yaml"
_DELETED = {
    ("dod-omn24239-outbox-settle", "AC5"),
    ("dod-omn24239-outbox-settle", "AC6"),
    ("dod-omn24239-outbox-settle", "AC7"),
    ("dod-omn24239-outbox-settle-entry", "AC8"),
    ("dod-omn24239-outbox-settle-auto-wired", "AC8"),
}


def _document() -> dict:
    return yaml.safe_load(_CONTRACT.read_text(encoding="utf-8"))


def test_the_deleted_bindings_are_retired() -> None:
    found: set[tuple[str, str]] = set()
    for entry in _document()["dod_evidence"]:
        for retired in entry.get("supersedes_ac_binding", []):
            assert retired["reason_kind"] == "no_longer_applicable"
            assert retired["reason"]
            assert retired["retired_by"]
            assert retired["retired_at"]
            found.add((retired["item"], retired["label"]))
    assert found == _DELETED


def test_the_contract_claims_no_deleted_criterion_text() -> None:
    labels = {
        acceptance["id"]
        for requirement in _document()["requirements"]
        for acceptance in requirement["acceptance"]
    }
    # AC9 is the review gateway store-key criterion this ticket gained, AC22 the
    # drift-to-lane-queue criterion, AC23 the flagged env file delivery criterion,
    # AC24 the owner lane follow-up criterion, AC27 the lane credential map
    # criterion, AC32 the parted ledger rows read, AC35 the pinned tree check
    # receipt, AC38 the history import of carried rows, AC44 the declared write of
    # an empty lab proof lane list, AC45 every reader of that list refusing it,
    # AC49 the ticket and pull request rows read narrowed in the store, AC50 the
    # damaged package drift in the PR watcher's environment, AC53 each ledger
    # query caller's share of slots and held windows, AC54 the query node's health
    # reading unhealthy while the service is full, AC60 the container-restarts
    # condition reading pods over the cluster API. AC62 is the disk writer
    # reading criterion: a declared host unit keeps a minute by minute series
    # of who wrote to the disks.
    assert labels == {
        "AC1",
        "AC2",
        "AC3",
        "AC4",
        "AC9",
        "AC22",
        "AC23",
        "AC24",
        "AC27",
        "AC32",
        "AC35",
        "AC38",
        "AC44",
        "AC45",
        "AC49",
        "AC50",
        "AC53",
        "AC54",
        "AC60",
        "AC62",
    }
