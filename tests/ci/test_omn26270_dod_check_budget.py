"""The OMN-26270 contract's dod checks fit the hosted verifier's per-check budget.

The hosted repo-evidence verifier gives each check 300 s and reports a check
that overruns as unverifiable, which fails dod-verify. The lock-pins item ran
tests/nodes/test_work_contract_checks.py, whose controls walk the whole work
contract corpus and took more than 420 s on a lab host; the pin proof itself is
tests/nodes/test_work_contract_pins_current.py (27 s).
"""

from pathlib import Path

import yaml

CONTRACT = Path(__file__).parents[2] / "contracts" / "OMN-26270.yaml"
CORPUS_WIDE_CONTROLS = "tests/nodes/test_work_contract_checks.py"


def test_no_dod_check_runs_the_corpus_wide_controls() -> None:
    items = yaml.safe_load(CONTRACT.read_text())["dod_evidence"]
    offenders = [
        item["id"]
        for item in items
        for check in item.get("checks", [])
        if CORPUS_WIDE_CONTROLS in str(check.get("check_value", ""))
    ]
    assert not offenders, f"checks that overrun the 300 s verifier budget: {offenders}"


def test_lock_pins_item_still_runs_the_pins_test() -> None:
    items = {i["id"]: i for i in yaml.safe_load(CONTRACT.read_text())["dod_evidence"]}
    cmds = [c["check_value"] for c in items["dod-omn26270-lock-pins-current"]["checks"]]
    assert any("tests/nodes/test_work_contract_pins_current.py" in c for c in cmds)
