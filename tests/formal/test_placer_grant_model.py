# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The start-grant model: a paused launcher cannot start the same job again.

The recorded-evidence tests run everywhere: ``results/SUMMARY.txt`` (written by
``placer_grant_tlc.py``) holds the sha256 of each module, config and output, and
every row names the assumptions it rests on. The live test runs the design and
the broken versions when ``TLA2TOOLS_JAR`` and java are present, and is reported
as skipped (not run), never as passed, when they are not. The live run leaves out
the controls and the design runs that take minutes; their recorded results are
bound above.
"""

from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

import pytest

from tests.formal import placer_grant_tlc as tlc

RESULTS = tlc.MODEL_DIR / "results"
# Design runs of minutes each: recorded and bound, not run again by the test.
LONG = ("Model_dup", "Model_lost", "Model_down", "Model_wide", "live_held")


def _rows() -> dict[str, str]:
    lines = (RESULTS / "SUMMARY.txt").read_text(encoding="utf-8").splitlines()
    skip = ("tlc:", "model:")
    return {line.split(" ", 1)[0]: line for line in lines if not line.startswith(skip)}


def _cell(row: str, name: str) -> str:
    found = re.search(rf"(?:^| ){name}=(\S+)", row)
    assert found, (name, row)
    return found.group(1)


def _constants(name: str) -> dict[str, str]:
    return dict(re.findall(r"(\w+) = (\S+)", tlc.config_text(name)))


def test_placer_start_once_paused_launcher_is_excluded_results_bind() -> None:
    text = (RESULTS / "SUMMARY.txt").read_text(encoding="utf-8")
    for module in tlc.MODULES:
        assert f"model: {module.name} sha256={tlc.sha(module)}" in text
    rows = _rows()
    assert set(rows) == set(tlc.EXPECTED)
    configs = {path.stem for path in tlc.MODEL_DIR.glob("*.cfg")}
    assert configs == set(tlc.EXPECTED) - set(tlc.CONTROLS)
    for name, row in rows.items():
        assert _cell(row, "out_sha256") == tlc.sha(RESULTS / f"{name}.out")
        if name not in tlc.CONTROLS:
            assert _cell(row, "cfg_sha256") == tlc.sha(tlc.MODEL_DIR / f"{name}.cfg")
        assert f"assumes={','.join(tlc.assumptions(name))} " in row
        assert row.endswith(f"result={tlc.EXPECTED[name]}"), row


def test_placer_start_once_paused_launcher_is_excluded_one_knob_each() -> None:
    for name, (knob, design, rule) in tlc.MUTATIONS.items():
        mutant = _constants(name)
        assert mutant[knob] != design, name
        others = {
            other: value for other, value, _ in tlc.MUTATIONS.values() if other != knob
        }
        for other, value in others.items():
            assert mutant[other] == value, (name, other)
        assert mutant["Grants"] == "TRUE", name
        assert f"INVARIANTS TypeOK {rule}\n" in tlc.config_text(name)


@pytest.mark.timeout(900)
def test_placer_start_once_paused_launcher_is_excluded_live(tmp_path: Path) -> None:
    jar = os.environ.get("TLA2TOOLS_JAR")
    if not jar or not (os.environ.get("JAVA") or shutil.which("java")):
        pytest.skip("NOT RUN: the model checker is absent (TLA2TOOLS_JAR and java)")
    results = tmp_path / "results"
    results.mkdir()
    wrong = []
    for name, expected in tlc.EXPECTED.items():
        if name in LONG or name in tlc.CONTROLS:
            continue
        row = tlc.run(name, jar, tmp_path, results)
        if not row.endswith(f"result={expected}"):
            wrong.append(row)
    assert not wrong
