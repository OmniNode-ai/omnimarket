# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-18603: the contract pins the live criteria AC1 to AC6 and retires the gone AC7.

The ticket was rewritten after this contract was written: it now carries AC1 to AC6 and no
AC7, so the criteria-drift check read AC1 to AC6 as added and AC7 as deleted. The contract
retires its AC7 claim by entry (the item still runs its own tests) and pins the six live
criteria by hash in an ac_bindings record of its own item. No criterion line is edited, and
the pin does not claim the hook-drainer criteria are delivered.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_dod_verify.services.criteria_drift import (
    compare_criteria,
    extract_criteria_pins,
)
from omnimarket.occ_contract_pin import criterion_hash

pytestmark = pytest.mark.unit

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-18603.yaml"
NEW_ITEM = "dod-omn18603-live-criteria-pinned"

CRITERIA = {
    "AC1": "AC1: the health check reports SUPERVISOR ABSENT as a distinct condition from a silent or dead drainer -- falsifier: a red test constructs a state in which the status file is fresh and the journal shallow but launchd does not hold `ai.omninode.hook-emit-drainer`, and asserts a non-zero exit naming the supervisor; it fails against today's `hook_emit_health.py`, which reads only the status file and journal depth",
    "AC2": "AC2: the supervisor's presence is checked somewhere that runs while a session is already in flight, not only at SessionStart -- falsifier: with the drainer killed and launchd booted out mid-session, a signal is produced within the declared interval with no new session started; today two sessions had to start before anything could have looked, and neither produced a logged alert",
    "AC3": 'AC3: `hook_edge_freshness.py` either acquires a caller that collects its samples, or is removed -- falsifier: `grep -rn "hook_edge_freshness" --include=*.sh --include=*.py --include=*.yml omniclaude/ | grep -v tests/ | grep -v "lib/hook_edge_freshness.py"` returns at least one call site, or the module and its tests are gone; today that grep returns only a prose mention in `hook_emit_drainer.py:91`',
    "AC4": "AC4: the 15-minute silence threshold is stated as a deliberate choice against the cost of the gap it admits, or reduced -- falsifier: `DEFAULT_MAX_SILENCE_SECONDS` carries a comment naming the worst-case undetected loss at its value, computed from the measured journal fill rate (603 records in \\~40 minutes on 2026-09-17), or the constant is lowered and the test pinning it updated",
    "AC5": "AC5 (labelled criterion — the repair must be reachable without this ticket's author): a machine whose supervisor is absent is repaired by a sanctioned command that a reader finds from the alert text itself, not by knowing `install-hook-emit-drainer.sh` exists -- falsifier: the alert message names the exact command to run; a reader given only the alert string can repair the machine, and a test asserts the command string appears in the message",
    "AC6": "AC6: gh pr checks green on the PR before merge, or any red context named and attributed -- falsifier: the squash sha and check summary cited on this ticket",
}
TICKET_BODY = (
    "## Acceptance criteria\n\n"
    + "".join(f"- [ ] {text}\n" for text in CRITERIA.values())
    + "\nAnnotation: the chain itself is NOT broken.\n"
)


def _contract() -> dict[str, object]:
    loaded = yaml.safe_load(CONTRACT.read_text())
    assert isinstance(loaded, dict)
    return loaded


def _items(contract: dict[str, object]) -> list[dict[str, object]]:
    """The items as the verifier reads them: provenance records rejoin their item.

    The repo bans an ``ac_bindings`` key on a contract item, so the records live
    under ``context.ac_binding_provenance`` and are put back here for the pin reader.
    """
    items = contract["dod_evidence"]
    assert isinstance(items, list)
    context = contract.get("context")
    provenance = context.get("ac_binding_provenance", {}) if context else {}
    return [
        {**item, "ac_bindings": provenance[item["id"]]}
        if item["id"] in provenance
        else item
        for item in items
    ]


def _drift(contract: dict[str, object], body: str = TICKET_BODY) -> list[str]:
    pins = extract_criteria_pins(contract, _items(contract))
    assert pins is not None
    drift, _ = compare_criteria(pins, "OMN-18603", body)
    return [d.summary() for d in drift]


def test_contract_has_no_drift_from_the_ticket_criteria() -> None:
    assert _drift(_contract()) == []


def test_each_live_label_has_a_record_pinned_to_its_live_text() -> None:
    item = next(i for i in _items(_contract()) if i["id"] == NEW_ITEM)
    records = {r["label"]: r["criterion_hash"] for r in item["ac_bindings"]}
    assert records == {k: criterion_hash(v) for k, v in CRITERIA.items()}


def test_the_gone_ac7_is_retired_by_entry() -> None:
    entries = [
        e for i in _items(_contract()) for e in i.get("supersedes_ac_binding", [])
    ]
    assert [e["label"] for e in entries] == ["AC7"]
    assert entries[0]["reason_kind"] == "no_longer_applicable"


def test_seeded_control_an_edited_criterion_is_read_as_drift() -> None:
    body = TICKET_BODY.replace("AC6: gh pr checks green", "AC6: gh pr checks red")
    assert any("AC6" in line for line in _drift(_contract(), body))


def test_seeded_control_dropping_the_retirement_is_read_as_drift() -> None:
    contract = _contract()
    for item in contract["dod_evidence"]:
        if item["id"] == NEW_ITEM:
            item["supersedes_ac_binding"] = []
    assert any("deleted" in line for line in _drift(contract))


def test_the_pin_rides_with_the_alarm_change_it_was_written_for() -> None:
    """The pin item's tests include one that needs the alarm change's product code.

    A pin alone reads only the contract, so it passes at the merge base and the
    repo-evidence control refuses it as an always-pass. The job-exit brief module
    and the test the contract's alarm item binds exist only with this change.
    """
    from omnimarket.nodes.node_silent_failure_alarm_effect.handlers.job_exit_brief import (
        prepare_job_brief,
    )

    assert callable(prepare_job_brief)
    alarm = next(
        i for i in _items(_contract()) if i["id"] == "dod-omn18603-alarm-brief-checked"
    )
    command = alarm["checks"][0]["check_value"]
    bound_test = next(w for w in command.split() if w.endswith(".py"))
    assert (CONTRACT.parents[1] / bound_test).is_file()
