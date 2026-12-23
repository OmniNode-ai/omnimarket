# SPDX-License-Identifier: MIT
"""OMN-21949 AC1: the model runner works through the container fallback.

The container sees only the model directory (mounted as its working directory), so
TLC's metadir has to be a path relative to that directory. A host temporary path,
absolute or outside the mount, makes every config error before TLC checks anything.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

from tests.formal import ledger_reducer_judge_tlc as runner


@pytest.mark.unit
def test_tlc_metadir_is_inside_the_mounted_model_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model_dir = tmp_path / "model"
    (model_dir / "results").mkdir(parents=True)
    monkeypatch.setattr(runner, "MODEL_DIR", model_dir)
    seen: list[tuple[str, bool]] = []

    def fake_run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        meta = argv[argv.index("-metadir") + 1]
        assert "-cleanup" not in argv  # it deletes states/ under parallel configs
        seen.append((meta, (Path(kwargs["cwd"]) / meta).is_dir()))
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(runner.subprocess, "run", fake_run)

    runner._tlc(["docker", "run", "java"], "C1_receipt_before_commit")

    [(meta, existed_during_the_run)] = seen
    assert not Path(meta).is_absolute()
    assert (model_dir / meta).resolve().is_relative_to(model_dir.resolve())
    assert existed_during_the_run
    assert not (model_dir / meta).exists()
