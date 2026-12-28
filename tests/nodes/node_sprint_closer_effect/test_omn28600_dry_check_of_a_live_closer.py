# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The closer's real reader keeps the check of a dry verifier run, with an evidence folder set (OMN-28600).

The closer runs the real verifier command line, with stub checks, as a process and reads its output itself.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, cast

import pytest

from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_sources import (
    DodVerifyCall,
    LiveSprintCloserSources,
)
from omnimarket.nodes.node_sprint_closer_effect.models import (
    EnumCheckStatus,
    EnumCloserVerdict,
    ModelSprintCloserPlan,
)
from tests.nodes.node_dod_verify.fixtures.omn28600_stub_verifier import write_launcher
from tests.nodes.node_sprint_closer_effect.closer_seam import AllowingCloseout
from tests.nodes.node_sprint_closer_effect.test_sprint_closer_unrun_retry import (
    _TRIES,
    _WAIT,
    _Clock,
    _declared,
    _Linear,
    clock,
)

__all__ = ["clock"]

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[3]
PLAN = ModelSprintCloserPlan(
    project_id="p", owner_assignees=("Owner",), actor="closer", dry_run=False
)


def _dod(tmp_path: Path, verdict: str, root: Path | None) -> DodVerifyCall:
    spy = tmp_path / "spy.log"
    spy.write_text("", encoding="utf-8")
    env = {
        "STUB_VERDICT": verdict,
        "SPY_LOG": str(spy),
        "DOD_VERIFY_HISTORICAL_REPLAY": "1",
        "ONEX_EVIDENCE_ROOT": str(root) if root else "",
    }
    return DodVerifyCall(
        home_root=tmp_path,
        python=str(write_launcher(tmp_path)),
        extra_pythonpath=os.pathsep.join([str(ROOT / "src"), str(ROOT)]),
        child_env=env,
    )


@pytest.mark.parametrize("with_root", [True, False])
def test_one_json_answer_is_kept_by_the_closers_reader(
    tmp_path: Path, with_root: bool
) -> None:
    root = tmp_path / "evidence" if with_root else None

    call = _dod(tmp_path, "verified", root)
    # A run hands the reader its stored verification time; this reader is asked directly.
    call.timeout_seconds = _declared("verify_timeout_s")

    _ref, error, checks = call.run("OMN-1")

    assert error is None
    assert [c.status for c in checks] == [EnumCheckStatus.PASS]


def test_real_run_keeps_its_records_of_a_live_closer_whose_check_is_dry(
    tmp_path: Path, clock: _Clock
) -> None:
    root = tmp_path / "evidence"
    linear = _Linear()
    sources = LiveSprintCloserSources(
        linear=cast(Any, linear),
        dod=_dod(tmp_path, "behind_then_verified", root),
        closeout=AllowingCloseout(),
    )

    outcome = sources.run_ticket(PLAN, "OMN-1")

    assert outcome.verdict is EnumCloserVerdict.CLOSE
    assert linear.done == ["OMN-1"]
    assert clock.sleeps == [_declared(_WAIT)]
    assert sources.limits is not None
    assert sources.limits.unrun_max_tries == _declared(_TRIES)
    assert (tmp_path / "spy.log").read_text().split() == ["collect", "collect"]
    assert not root.exists()
