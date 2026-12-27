# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The queue model: a launch authority ends by revocation, not by a lapsed lease.

The recorded-evidence test runs everywhere: ``results/SUMMARY.txt`` (written by
``placer_queue_grant_tlc.py``) holds the sha256 of each module, config and output.
The live test runs the design and every broken version when ``TLA2TOOLS_JAR`` and
java are present, and is reported as skipped (not run), never as passed, when
they are not.
"""

from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

import pytest

from tests.formal import placer_queue_grant_tlc as tlc


def _rows() -> dict[str, str]:
    lines = (tlc.RESULTS / "SUMMARY.txt").read_text(encoding="utf-8").splitlines()
    skip = ("tlc:", "model:")
    return {line.split(" ", 1)[0]: line for line in lines if not line.startswith(skip)}


def test_placer_start_once_launch_authority_is_revoked_not_lapsed_results_bind() -> (
    None
):
    text = (tlc.RESULTS / "SUMMARY.txt").read_text(encoding="utf-8")
    for module in tlc.MODULES:
        assert f"model: {module.name} sha256={tlc.sha(module)}" in text
    rows = _rows()
    assert set(rows) == set(tlc.cases())
    for name, row in rows.items():
        constants, inv, prop, _ = tlc.cases()[name]
        cfg = tlc.MODEL_DIR / f"{name}.cfg"
        assert cfg.read_text(encoding="utf-8") == tlc.config(constants, inv, prop)
        for label, path in (("cfg", cfg), ("out", tlc.RESULTS / f"{name}.out")):
            found = re.search(rf"{label}_sha256=(\S+)", row)
            assert found, (name, label)
            assert found.group(1) == tlc.sha(path), (name, label)
        assert row.endswith("ok=yes"), row


@pytest.mark.timeout(1500)
def test_placer_start_once_launch_authority_is_revoked_not_lapsed_live(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    jar = os.environ.get("TLA2TOOLS_JAR")
    java = os.environ.get("JAVA") or shutil.which("java")
    if not jar or not java:
        pytest.skip("NOT RUN: the model checker is absent (TLA2TOOLS_JAR and java)")
    # the run writes its configs and outputs: give it a copy, not the record
    model_dir = tmp_path / "placer_queue_grant"
    model_dir.mkdir()
    for module in tlc.MODULES:
        if module.parent == tlc.MODEL_DIR:
            shutil.copy(module, model_dir / module.name)
    (model_dir / "results").mkdir()
    monkeypatch.setattr(tlc, "MODEL_DIR", model_dir)
    monkeypatch.setattr(tlc, "RESULTS", model_dir / "results")
    wrong = [
        row
        for row in (tlc.run(name, jar, java) for name in tlc.cases())
        if not row.endswith("ok=yes")
    ]
    assert not wrong
