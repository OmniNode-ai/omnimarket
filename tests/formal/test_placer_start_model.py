# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The placer-start model, its recorded TLC results and its placer's blindness agree.

These tests check the recorded evidence and run everywhere:
``results/SUMMARY.txt`` (written by ``placer_start_tlc.py``) holds the sha256 of the
model, of each config and of each output, and every row names the assumptions it
rests on. They do not run the model checker: a CI runner has no java. To run the
checker again use ``placer_start_tlc.py``, which rewrites the results.
"""

from __future__ import annotations

import re

from tests.formal import placer_start_tlc as tlc

RESULTS = tlc.MODEL_DIR / "results"
# Actions of the placer in the design. They may read the line and durable receipts.
PLACER_ACTIONS = (
    "Lease",
    "Read",
    "Mark",
    "MarkRefused",
    "Send",
    "Request",
    "Holder",
    "Matches",
    "Unmatched",
    "Apply",
    "Settle",
    "ReadAbsent",
    "Reconcile",
    "Crash",
)


def _rows() -> dict[str, str]:
    lines = (RESULTS / "SUMMARY.txt").read_text(encoding="utf-8").splitlines()
    return {line.split(" ", 1)[0]: line for line in lines[2:]}


def _cell(row: str, name: str) -> str:
    found = re.search(rf"(?:^| ){name}=(\S+)", row)
    assert found, (name, row)
    return found.group(1)


def _knobs(name: str) -> dict[str, str]:
    text = (tlc.MODEL_DIR / f"{name}.cfg").read_text(encoding="utf-8")
    return dict(re.findall(r'^(?:CONSTANTS)?\s*(\w+) = "?(\w+)"?$', text, re.MULTILINE))


def test_placer_start_once_results_bind_to_the_current_model() -> None:
    text = (RESULTS / "SUMMARY.txt").read_text(encoding="utf-8")
    assert f"sha256={tlc.sha(tlc.MODEL_DIR / tlc.MODEL)}" in text
    rows = _rows()
    assert set(rows) == set(tlc.EXPECTED)
    assert {path.stem for path in tlc.MODEL_DIR.glob("*.cfg")} == set(tlc.EXPECTED)
    for name, row in rows.items():
        assert _cell(row, "cfg_sha256") == tlc.sha(tlc.MODEL_DIR / f"{name}.cfg")
        assert _cell(row, "out_sha256") == tlc.sha(RESULTS / f"{name}.out")
        assert _cell(row, "assumes") == ",".join(tlc.assumptions(name))
        assert row.endswith(f"result={tlc.EXPECTED[name]}"), row


def test_placer_start_once_each_broken_version_flips_one_knob() -> None:
    design = _knobs("Model")
    for name, (knob, rule) in tlc.MUTATIONS.items():
        mutant = _knobs(name)
        # Answers only widens what may happen; the design passes with it on too.
        changed = {k for k in design if design[k] != mutant[k]} - {"Answers"}
        assert changed == {knob}, name
        assert mutant[knob] == "FALSE"
        text = (tlc.MODEL_DIR / f"{name}.cfg").read_text(encoding="utf-8")
        assert f"INVARIANTS TypeOK {rule}\n" in text


def test_placer_start_once_placer_never_reads_the_process() -> None:
    """Never started, still running and ended without a receipt look alike to it."""
    model = (tlc.MODEL_DIR / tlc.MODEL).read_text(encoding="utf-8")
    bodies = dict(
        re.findall(r"^(\w+)(?:\([^)]*\))? ==(.*?)(?=^\S|\Z)", model, re.M | re.S)
    )
    for action in PLACER_ACTIONS:
        body = re.sub(r"\\\*.*", "", bodies[action])
        assert not re.search(r"\.st\b|\.ans\b|Started\(|\]\.st\b", body), action


def test_placer_start_once_design_checks_the_three_promises() -> None:
    """One start per attempt, no stale settlement, a lost answer stays unresolved."""
    text = (tlc.MODEL_DIR / "Model.cfg").read_text(encoding="utf-8")
    invariants = re.search(r"^INVARIANTS (.*)$", text, re.MULTILINE)
    assert invariants
    assert {"AtMostOneStart", "NoStaleSettle", "UnresolvedStaysHeld"} <= set(
        invariants.group(1).split()
    )
    assert _rows()["Model"].endswith(f"result={tlc.PASS}")


def test_placer_start_once_each_broken_version_gives_its_counterexample() -> None:
    for name, (_, rule) in tlc.MUTATIONS.items():
        text = (RESULTS / f"{name}.out").read_text(encoding="utf-8")
        assert f"Error: Invariant {rule} is violated." in text, name
        assert "State 1: <Initial predicate>" in text, name
        assert "State 2: <" in text, name
