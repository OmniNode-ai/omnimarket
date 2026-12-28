# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The queue model: one physical start per assignment and attempt.

The model covers assignment, guarded mark, send, physical start, claim, receipt
and settlement. CI has no model checker, so the evidence is the recorded run:
``placer_queue_grant_tlc.py`` writes ``results/SUMMARY.txt`` with the sha256 of
each module, config and output, and these tests bind the committed files to it.
The design cases pass every rule, and each planted or faulty version is recorded
with the rule that refuses it. Rerun the script after changing a module, the
design or a planted version.
"""

from __future__ import annotations

import re

from tests.formal import placer_queue_grant_tlc as tlc

# the sentences of the queue design and the rule that states each one
SENTENCES = {
    "at most one start per assignment and attempt": "AtMostOneStart",
    "a late answer never settles a newer generation": "NoStaleSettle",
    "a lost answer stays unresolved until reconciled": "UnresolvedStaysHeld",
}


def _rows() -> dict[str, str]:
    lines = (tlc.RESULTS / "SUMMARY.txt").read_text(encoding="utf-8").splitlines()
    skip = ("tlc:", "model:")
    return {line.split(" ", 1)[0]: line for line in lines if not line.startswith(skip)}


def _cell(row: str, name: str) -> str:
    found = re.search(rf"(?:^| ){name}=(\S+)", row)
    assert found, (name, row)
    return found.group(1)


def test_placer_start_once_queue_model_results_bind_to_the_files() -> None:
    text = (tlc.RESULTS / "SUMMARY.txt").read_text(encoding="utf-8")
    for module in tlc.MODULES:
        assert f"model: {module.name} sha256={tlc.sha(module)}" in text
    rows = _rows()
    assert set(rows) == set(tlc.cases())
    for name, row in rows.items():
        constants, inv, prop, _ = tlc.cases()[name]
        cfg = tlc.MODEL_DIR / f"{name}.cfg"
        assert cfg.read_text(encoding="utf-8") == tlc.config(constants, inv, prop)
        assert _cell(row, "cfg_sha256") == tlc.sha(cfg), name
        assert _cell(row, "out_sha256") == tlc.sha(tlc.RESULTS / f"{name}.out"), name
        assert _cell(row, "ok") == "yes", row
        expected = tlc.cases()[name][3]
        want = "PASS" if expected == "PASS" else f"VIOLATED {expected}"
        # the result is compared with the expected word, not only with "ok"
        assert f" result={want} expected={want.replace(' ', ':')} " in row, row


def test_placer_start_once_queue_model_design_holds_every_sentence() -> None:
    rows = _rows()
    for rule in SENTENCES.values():
        assert rule in tlc.RULES
    designs = [name for name in tlc.cases() if name.startswith("Model")]
    assert designs
    for name in designs:
        _, inv, _, expected = tlc.cases()[name]
        assert expected == "PASS", name
        assert set(SENTENCES.values()) <= set(inv), name
        assert _cell(rows[name], "result") == "PASS", rows[name]


def test_placer_start_once_queue_model_each_broken_version_is_refused() -> None:
    rows = _rows()
    broken = {
        **{name: rule for name, (_, _, rule) in tlc.PLANTED.items()},
        **{
            f"mut_{name}": rule
            for name, (_, rule) in tlc.FAULTS.items()
            # its fault is that the story of a clean start is gone
            if name != "refuses_all"
        },
    }
    for name, rule in broken.items():
        assert _cell(rows[name], "result") == "VIOLATED", rows[name]
        assert f"result=VIOLATED {rule} " in rows[name], rows[name]


def test_placer_start_once_queue_model_retry_and_lease_end_are_explored() -> None:
    cases = tlc.cases()
    assert cases["Model_retry"][0]["MaxAtt"] == 2
    assert cases["r4_retry_leaves_text_waiting"][0]["SkipOpen"] == '"retry"'
    assert cases["r4_retry_leaves_text_waiting"][0]["MaxAtt"] == 2
    assert cases["r5_consume_after_lease_end"][0]["ConsumeNeedsLease"] is False
    assert cases["Model"][0]["ConsumeNeedsLease"] is True


AFTER_EXIT = {
    "p13_exit_leaves_no_record": "AtMostOneStart",
    "p13_reopen_keeps_number": "AtMostOneStart",
    "p13_withdrawn_reopen_keeps_number": "AtMostOneStart",
    "p13_number_while_run_lives": "NewAttemptOnlyAfterTheRun",
}


def test_placer_start_once_queue_model_exit_and_reopen_together() -> None:
    rows = _rows()
    constants, inv, _, expected = tlc.cases()["Model_exit_reopen"]
    assert (constants["Audit"], constants["Deaths"], constants["Verdicts"]) == (
        True,
        True,
        True,
    )
    assert expected == "PASS"
    assert "AtMostOneStart" in inv
    assert _cell(rows["Model_exit_reopen"], "result") == "PASS"
    # the reopened work really starts, so the case does not pass by refusing it
    assert "result=VIOLATED NeverReopenedStarts " in rows["wit_reopened_starts"]
    for name, rule in AFTER_EXIT.items():
        assert f"result=VIOLATED {rule} " in rows[name], name
