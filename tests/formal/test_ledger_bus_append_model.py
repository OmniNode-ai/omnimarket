# SPDX-License-Identifier: MIT
"""The ledger bus append model, its recorded TLC results and its review note agree.

CI has no java, so the evidence is the recorded run: ``ledger_bus_append_tlc.py`` writes
``SUMMARY.txt`` with the digest of the model, of each config and of each config's output.
The committed results must be for the committed model and configs; ``Model.cfg`` must pass
every invariant and every liveness property; each control must fail exactly the property
named for it, with every invariant of ``Model.cfg`` still enabled; each witness must
violate its own predicate, which shows the state is reachable. Rerun
``tests/formal/ledger_bus_append_tlc.py`` after changing the model or a config.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

import pytest

MODEL_DIR = (
    Path(__file__).resolve().parents[2] / "docs" / "formal" / "ledger_bus_append"
)
RESULTS = MODEL_DIR / "results"
MODEL = "LedgerBusAppend.tla"
ROW_RE = re.compile(
    r"^(?P<name>\S+) cfg_sha256=(?P<cfg>\w+) out_sha256=(?P<out>\w+) result=(?P<result>.+)$"
)

INVARIANTS = (
    "TypeOK",
    "NoDuplicateRow",
    "ReceiptTruth",
    "SeqGapless",
    "SeqMatchesFileOrder",
    "EventTruth",
    "SeqMatchesEventOrder",
    "PrincipalInterleavingSerial",
    "GuardSeesAllPriorRows",
)
PROPERTIES = (
    "PROPERTIES EveryRequestAnswered EveryAcceptedRowProjected EveryRequestCompleted"
)
# control -> the one property it must violate. The first three are the ticket's controls.
CONTROLS = {
    "mut_commit_before_event": "EveryAcceptedRowProjected",
    "mut_seq_outside_lock": "SeqGapless",
    "mut_spool_new_id": "NoDuplicateRow",
    "mut_guard_lagging_projection": "GuardSeesAllPriorRows",
    "mut_commit_first": "EveryRequestAnswered",
    "mut_counter_authoritative": "SeqGapless",
    "mut_no_dedup": "NoDuplicateRow",
    "mut_no_dup_republish": "EveryAcceptedRowProjected",
    "mut_receipt_loss_no_replay": "EveryRequestCompleted",
    "mut_transitional_local": "EveryAcceptedRowProjected",
    "mut_two_appenders": "SeqMatchesEventOrder",
}
# TLC names no property for these, so the config checks the one it violates.
# Liveness controls whose dropped event, replayed behind its successor, would violate
# SeqMatchesEventOrder first: the config leaves that one invariant off.
ORDER_OFF = ("mut_commit_before_event", "mut_transitional_local")
SINGLE_PROPERTY = ("mut_receipt_loss_no_replay",)
POSITIVE = (
    "chk_refused",
    "chk_two_crashes",
    "mut_answer_before_event",
)
WITNESSES = {
    "wit_NeverBothRowsLanded": "NeverBothRowsLanded",
    "wit_NeverDuplicateReceipt": "NeverDuplicateReceipt",
    "wit_NeverRepublished": "NeverRepublished",
}


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _summary() -> tuple[str, dict[str, dict[str, str]]]:
    model_sha = ""
    rows: dict[str, dict[str, str]] = {}
    for line in (RESULTS / "SUMMARY.txt").read_text(encoding="utf-8").splitlines():
        if line.startswith("model:"):
            model_sha = line.split("sha256=")[1].strip()
        elif (m := ROW_RE.match(line)) is not None:
            rows[m["name"]] = {
                "cfg_sha256": m["cfg"],
                "out_sha256": m["out"],
                "result": m["result"],
            }
    return model_sha, rows


def _cfg(name: str) -> str:
    return (MODEL_DIR / f"{name}.cfg").read_text(encoding="utf-8")


def _cfg_invariants(name: str) -> tuple[str, ...]:
    found = re.search(r"^INVARIANTS (.*)$", _cfg(name), re.MULTILINE)
    return tuple(found.group(1).split()) if found else ()


def test_results_bind_to_the_current_model() -> None:
    model_sha, rows = _summary()
    assert model_sha == _sha(MODEL_DIR / MODEL), (
        "model changed: rerun ledger_bus_append_tlc.py"
    )
    for name, cells in rows.items():
        assert cells["cfg_sha256"] == _sha(MODEL_DIR / f"{name}.cfg"), name
        assert cells["out_sha256"] == _sha(RESULTS / f"{name}.out"), name


def test_every_config_has_a_recorded_result() -> None:
    _, rows = _summary()
    configs = {path.stem for path in MODEL_DIR.glob("*.cfg")}
    assert configs == set(rows)


def test_model_cfg_passes_every_invariant_and_liveness_property() -> None:
    _, rows = _summary()
    assert rows["Model"]["result"] == "PASS"
    assert _cfg_invariants("Model") == INVARIANTS
    assert PROPERTIES in _cfg("Model")
    assert "No error has been found" in (RESULTS / "Model.out").read_text(
        encoding="utf-8"
    )
    assert "GuardFromProjection = FALSE" in _cfg("Model")


@pytest.mark.parametrize(("name", "prop"), sorted(CONTROLS.items()))
def test_each_control_fails_its_own_property(name: str, prop: str) -> None:
    _, rows = _summary()
    assert rows[name]["result"] == f"VIOLATED {prop}"
    expected = tuple(
        i for i in INVARIANTS if name not in ORDER_OFF or i != "SeqMatchesEventOrder"
    )
    assert set(_cfg_invariants(name)) == set(expected), (
        "every other invariant stays enabled"
    )
    if prop not in INVARIANTS:
        # A liveness control checks the one property it violates, as TLC names it.
        assert f"PROPERTIES {prop}" in _cfg(name).splitlines()
    assert prop in INVARIANTS or prop in PROPERTIES


@pytest.mark.parametrize("name", POSITIVE)
def test_positive_controls_pass(name: str) -> None:
    _, rows = _summary()
    assert rows[name]["result"] == "PASS"


@pytest.mark.parametrize(("name", "predicate"), sorted(WITNESSES.items()))
def test_each_witness_reaches_its_state(name: str, predicate: str) -> None:
    _, rows = _summary()
    assert rows[name]["result"] == f"VIOLATED {predicate}"
    assert not re.search(r"^PROPERTIES ", _cfg(name), re.MULTILINE)
    base = [
        line
        for line in _cfg("Model").splitlines()
        if not line.startswith(("PROPERTIES", "INVARIANTS", "\\*"))
    ]
    wit = [
        line
        for line in _cfg(name).splitlines()
        if not line.startswith(("PROPERTIES", "INVARIANTS", "\\*"))
    ]
    assert base == wit, "a witness changes only its check line"


def test_lagging_guard_control_flips_the_guard_knob() -> None:
    assert "GuardFromProjection = TRUE" in _cfg("mut_guard_lagging_projection")


def test_review_note_names_what_a_third_reviewer_checks() -> None:
    note = (MODEL_DIR / "REVIEW.txt").read_text(encoding="utf-8")
    assert note.startswith("# Review note")
    for name in (
        "commit_before_event",
        "seq_outside_lock",
        "spool_new_id",
        "guard_lagging_projection",
        "PrincipalInterleavingSerial",
        "GuardSeesAllPriorRows",
        "SeqMatchesEventOrder",
    ):
        assert name in note, name
    assert "Verdict:" in note
