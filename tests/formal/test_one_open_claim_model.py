# SPDX-License-Identifier: MIT
"""The one-open-claim model and its recorded TLC results agree.

CI has no java, so the evidence is the recorded run: ``one_open_claim_tlc.py`` writes
``SUMMARY.txt`` with the digest of the model, of each config and of each config's output.
``Model.cfg`` and ``chk_second_request.cfg`` must pass every invariant; each planted
version and the resolver hazard must violate the invariant named for it; each witness
must violate its invariant, which shows the state is reachable. Rerun
``tests/formal/one_open_claim_tlc.py`` after changing the model or a config.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

import pytest

MODEL_DIR = Path(__file__).resolve().parents[2] / "docs" / "formal" / "one_open_claim"
RESULTS = MODEL_DIR / "results"
MODEL = "OneOpenClaim.tla"
ROW_RE = re.compile(
    r"^(?P<name>\S+) cfg_sha256=(?P<cfg>\w+) out_sha256=(?P<out>\w+) result=(?P<result>.+)$"
)
PLANTED = {
    "mut_only_newest": "NoSecondOpen",
    "mut_any_close_closes_all": "NoSecondOpen",
    "mut_order_by_stamp": "NoSecondOpen",
    "mut_child_dropped_before_resolve": "NoSecondOpen",
    "mut_decide_before_lock": "NoSecondOpen",
    "mut_same_run_accepted": "NoSecondOpen",
    "mut_unreadable_accepted": "NoSecondOpen",
    "mut_failover_not_judged": "NoSecondOpen",
    "mut_replace_without_launcher_read": "ReplaceOnlyTheGone",
    "mut_replace_without_engine_read": "ReplaceOnlyTheGone",
    "mut_reads_swapped": "ReplaceOnlyTheGone",
    "mut_queued_counts_as_stored": "EngineNeedsItsClaim",
    "mut_misleading_replay": "EngineNeedsItsClaim",
    "haz_no_run_guard": "LiveEngineStaysOpen",
}
WITNESSES = (
    "NeverStartsAfterAClose",
    "NeverReplacedAndStarted",
    "NeverFailoverStarts",
    "NeverRefused",
    "NeverDeadWithLiveEngine",
    "NeverChildWhileOpen",
)


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _summary() -> tuple[str, dict[str, dict[str, str]]]:
    model_sha = ""
    rows: dict[str, dict[str, str]] = {}
    for line in (RESULTS / "SUMMARY.txt").read_text(encoding="utf-8").splitlines():
        if line.startswith("model:"):
            model_sha = line.split("sha256=")[1].strip()
        elif (match := ROW_RE.match(line)) is not None:
            rows[match["name"]] = match.groupdict()
    return model_sha, rows


def test_one_open_claim_per_lane_results_bind_to_the_current_model() -> None:
    model_sha, rows = _summary()
    assert model_sha == _sha(MODEL_DIR / MODEL), "model changed: rerun the runner"
    assert {path.stem for path in MODEL_DIR.glob("*.cfg")} == set(rows)
    for name, cells in rows.items():
        assert cells["cfg"] == _sha(MODEL_DIR / f"{name}.cfg"), name
        assert cells["out"] == _sha(RESULTS / f"{name}.out"), name


@pytest.mark.parametrize("name", ["Model", "chk_second_request"])
def test_one_open_claim_per_lane_design_passes(name: str) -> None:
    _, rows = _summary()
    assert rows[name]["result"] == "PASS"
    assert "No error has been found" in (RESULTS / f"{name}.out").read_text()


@pytest.mark.parametrize(("name", "invariant"), sorted(PLANTED.items()))
def test_one_open_claim_per_lane_planted_version_is_refuted(
    name: str, invariant: str
) -> None:
    _, rows = _summary()
    assert rows[name]["result"] == f"VIOLATED {invariant}"


@pytest.mark.parametrize("witness", WITNESSES)
def test_one_open_claim_per_lane_witness_reaches_its_state(witness: str) -> None:
    _, rows = _summary()
    assert rows[f"wit_{witness}"]["result"] == f"VIOLATED {witness}"
