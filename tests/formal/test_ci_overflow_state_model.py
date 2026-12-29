# SPDX-License-Identifier: MIT
"""The CI overflow state model and its recorded TLC results agree.

CI has no java, so the evidence is the recorded run: ``ci_overflow_tlc.py`` writes
``SUMMARY.txt`` with the digest of each model, of each config and of each config's output.
The committed results must be for the committed models and configs; every passing config
must pass with ``No error has been found`` in its output; each mutation sets one knob
to FALSE and must fail the property named for it;
each witness must violate its invariant, which shows the state is reachable. Rerun
``tests/formal/ci_overflow_tlc.py`` after changing a model or a config.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

import pytest

MODEL_DIR = Path(__file__).resolve().parents[2] / "docs" / "formal" / "ci_overflow"
RESULTS = MODEL_DIR / "results"
MODELS = ("CiOverflow.tla", "CiOverflowLoad.tla")
JAR_SHA = "936a262061c914694dfd669a543be24573c45d5aa0ff20a8b96b23d01e050e88"
PASSING = (
    "Model",
    "Model_three",
    "Model_two_questions",
    "Model_two_settings",
    "Model_two_runs",
    "Model_progress",
    "Load",
)
ROW_RE = re.compile(
    r"^(?P<name>\S+) cfg_sha256=(?P<cfg>\w+) out_sha256=(?P<out>\w+) result=(?P<result>.+)$"
)

# config name: (the one knob it sets to FALSE, the property that must break)
MUT = {
    "mut_limit_not_checked": ("CheckLimit", "DayLimit"),
    "mut_unknown_gives_place_back": ("UnknownKeeps", "RefundOnlyProven"),
    "mut_second_delivery_refuses": ("ForeignUnknown", "RefundOnlyProven"),
    "mut_switched_off_refuses": ("OffUnknown", "RefundOnlyProven"),
    "mut_no_durable_claim": ("DurableClaim", "OneRun"),
    "mut_no_asked_floor": ("Floor", "OneCountedStart"),
    "mut_id_without_time": ("IdBindsTime", "OneCountedStart"),
    "mut_late_success_accepted": ("GiveUpFinal", "RunHereNeverAccept"),
    "mut_accept_while_running": ("EndedOnly", "AcceptedOnlyEnded"),
    "mut_any_attempt": ("OwnAttempt", "AcceptedIsOwn"),
    "mut_second_run_accepted": ("FirstRunStays", "AcceptedIsOwn"),
    "mut_title_alone": ("MatchPath", "AcceptedIsOwn"),
    "mut_late_decision_reopens": ("OnlyAsked", "ClosedStaysClosed"),
    "mut_commit_without_time_rule": ("TimeRule", "NoReserveLate"),
    "mut_mode_only_at_compute": ("ModeAtCommit", "NoReserveSwitchedOff"),
    "mut_old_overload": ("SinceSame", "NoOldReading"),
    "mut_other_terms": ("TermsEqual", "NoOtherTerms"),
    "mut_backlog_last_arrival": ("BacklogOnce", "ReservedOnStoredReading"),
    "mut_decision_without_backlog": ("NeedBacklog", "NoReserveWithoutBacklog"),
    "mut_decision_of_other_job": ("JobBound", "NoReserveOtherJob"),
    "mut_no_reread_before_command": ("Rereads", "NoStartSwitchedOff"),
    "mut_no_deadline_before_send": ("SendDeadline", "NoStartAfterExpiry"),
    "mut_time_does_not_close": ("TimeCloses", "EveryQuestionEnds"),
    "mut_no_own_limit": ("OwnLimit", "EveryRunEnds"),
}
LOAD_MUT = {
    "load_mut_seen_in_the_future": ("SeenMin", "NoFutureSeen"),
    "load_mut_late_event_taken": ("JudgedGuard", "LateChangesNothing"),
    "load_mut_old_terms_survive": ("Wipe", "NothingUnderOldTerms"),
    "load_mut_measured_forgotten": ("KeepMeasured", "NeverFreshAgain"),
    "load_mut_silence_keeps_since": ("SilenceEnds", "SilenceRestarts"),
    "load_mut_negative_age_fresh": ("NonNegative", "NoLaterHostCounts"),
}
WITNESSES = {
    "wit_NeverAccepted": "NeverAccepted",
    "wit_NeverRefusedByLimit": "NeverRefusedByLimit",
    "wit_NeverLostAnswerStillEnds": "NeverLostAnswerStillEnds",
    "wit_NeverPrunedAskedAgain": "NeverPrunedAskedAgain",
    "wit_NeverDayTurnsOpen": "NeverDayTurnsOpen",
    "wit_NeverSupersededStarts": "NeverSupersededStarts",
    "wit_NeverRefusedKeepsPlace": "NeverRefusedKeepsPlace",
    "load_wit_NeverOvertaxed": "NeverOvertaxed",
    "load_wit_NeverRecoveredByTerms": "NeverRecoveredByTerms",
}
# invariants a mutation leaves out, because the same fault breaks them too and TLC
# stops at the first one it meets
ALSO_BROKEN = {
    "mut_no_asked_floor": ("ClosedStaysClosed", "RunHereNeverAccept"),
    "mut_id_without_time": ("ClosedStaysClosed", "RunHereNeverAccept"),
    "mut_late_success_accepted": ("ClosedStaysClosed",),
    "mut_unknown_gives_place_back": ("StartAndSeenCommute",),
}


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _summary() -> tuple[str, dict[str, str], dict[str, dict[str, str]]]:
    jar_sha = ""
    model_shas: dict[str, str] = {}
    rows: dict[str, dict[str, str]] = {}
    for line in (RESULTS / "SUMMARY.txt").read_text(encoding="utf-8").splitlines():
        if line.startswith("tlc:"):
            jar_sha = line.split("jar_sha256=")[1].strip()
        elif line.startswith("model:"):
            name, digest = line.split("sha256=")
            model_shas[name.split("model:")[1].strip()] = digest.strip()
        elif (m := ROW_RE.match(line)) is not None:
            rows[m["name"]] = {
                "cfg_sha256": m["cfg"],
                "out_sha256": m["out"],
                "result": m["result"],
            }
    return jar_sha, model_shas, rows


def _cfg_invariants(name: str) -> list[str]:
    text = (MODEL_DIR / f"{name}.cfg").read_text(encoding="utf-8")
    found = re.search(r"^INVARIANTS (.*)$", text, re.MULTILINE)
    return found.group(1).split() if found else []


def _knobs_off(name: str) -> list[str]:
    text = (MODEL_DIR / f"{name}.cfg").read_text(encoding="utf-8")
    return re.findall(r"^\s+(\w+) = FALSE$", text, re.MULTILINE)


def _constants(name: str) -> set[str]:
    text = (MODEL_DIR / f"{name}.cfg").read_text(encoding="utf-8")
    return set(re.findall(r"^\s+(\w+) = ", text, re.MULTILINE))


def test_ci_overflow_results_bind_to_the_current_models() -> None:
    _, model_shas, rows = _summary()
    assert set(model_shas) == set(MODELS)
    for name in MODELS:
        assert model_shas[name] == _sha(MODEL_DIR / name), (
            "model changed: rerun ci_overflow_tlc.py"
        )
    for name, cells in rows.items():
        assert cells["cfg_sha256"] == _sha(MODEL_DIR / f"{name}.cfg"), name
        assert cells["out_sha256"] == _sha(RESULTS / f"{name}.out"), name


def test_ci_overflow_jar_digest_is_the_pinned_one() -> None:
    jar_sha, _, _ = _summary()
    assert jar_sha == JAR_SHA


def test_ci_overflow_every_config_has_exactly_one_recorded_result() -> None:
    _, _, rows = _summary()
    configs = {path.stem for path in MODEL_DIR.glob("*.cfg")}
    assert configs == set(rows)
    assert len(rows) == len(configs)


@pytest.mark.parametrize("name", PASSING)
def test_ci_overflow_passing_configs_pass(name: str) -> None:
    _, _, rows = _summary()
    assert rows[name]["result"] == "PASS"
    out = (RESULTS / f"{name}.out").read_text(encoding="utf-8")
    assert "No error has been found" in out


def test_ci_overflow_the_design_has_every_knob_on() -> None:
    # Core is a bound on the cast, not a rule of the design
    for name in PASSING:
        assert set(_knobs_off(name)) <= {"Core"}, name


def test_ci_overflow_every_broken_version_and_witness_is_listed() -> None:
    configs = {path.stem for path in MODEL_DIR.glob("*.cfg")}
    assert configs == set(PASSING) | set(MUT) | set(LOAD_MUT) | set(WITNESSES)


@pytest.mark.parametrize(
    ("name", "knob_and_property"),
    sorted({**MUT, **LOAD_MUT}.items()),
)
def test_ci_overflow_each_mutation_fails_its_own_property(
    name: str, knob_and_property: tuple[str, str]
) -> None:
    knob, prop = knob_and_property
    _, _, rows = _summary()
    assert rows[name]["result"] == f"VIOLATED {prop}"
    base = "Load" if name in LOAD_MUT else "Model"
    assert [off for off in _knobs_off(name) if off != "Core"] == [knob]
    assert _constants(name) == _constants(base)
    if _cfg_invariants(name):
        left_out = set(ALSO_BROKEN.get(name, ()))
        assert prop not in left_out
        assert _cfg_invariants(name) == [
            inv for inv in _cfg_invariants(base) if inv not in left_out
        ]
    else:
        text = (MODEL_DIR / f"{name}.cfg").read_text(encoding="utf-8")
        assert f"PROPERTIES {prop}\n" in text


@pytest.mark.parametrize(("name", "invariant"), sorted(WITNESSES.items()))
def test_ci_overflow_each_witness_reaches_its_state(name: str, invariant: str) -> None:
    _, _, rows = _summary()
    assert rows[name]["result"] == f"VIOLATED {invariant}"


def test_ci_overflow_every_witness_row_is_violated() -> None:
    _, _, rows = _summary()
    for name, cells in rows.items():
        if name.startswith("wit_"):
            assert cells["result"].startswith("VIOLATED "), name
