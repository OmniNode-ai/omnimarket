# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One over-limit ``code_draft`` unit through the lab work executor against a real model (OMN-28244 AC6, AC7).

Opt-in like ``test_code_split_live_job``, whose fixed job and parent tests it sends as a draft. The executor checks the
tree out at a commit and builds the loop request itself, so the split happens only if it hands the interface on.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.nodes.node_lab_work_unit_effect import ModelLabWorkUnitRequest
from omnimarket.nodes.node_lab_work_unit_effect.models import ModelLabCodeDraft
from omnimarket.nodes.node_lab_work_unit_effect.protocols import (
    LocalShellLabWorkExecutor,
)
from tests.nodes.node_delegated_code_edit_orchestrator.test_code_split_live_job import (
    _HOST_ENVIRON,
    LIMIT_MODEL,
    NAMES,
    _request,
    _tree,
)

#: The ``onex`` a lab work unit runs here: this checkout's edit loop, with the run-local limit store of the test above.
_LIMITED_ONEX = """#!{python}
import sys

from omnimarket.cli.cli_code_edit import code_edit_group
from omnimarket.handlers.overlay_store import customer_path_settings
from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore

store = InMemoryOverlayStore()


async def read_current(overlay_id):
    return {{"document": {{"limits": [{{"model": "{model}", "expected_answer_tokens": 1000}}]}}}}


store.read_current = read_current
declared = customer_path_settings.declared_store_from_inputs
customer_path_settings.declared_store_from_inputs = lambda overlay_id, environ: (
    store if overlay_id == "code_answer_size_limits" else declared(overlay_id, environ)
)
code_edit_group.main(sys.argv[2:])
"""


@pytest.mark.live_model
@pytest.mark.kafka
@pytest.mark.timeout(1800)
@pytest.mark.skipif(
    os.environ.get("OMN_ALLOW_LIVE_LADDER") != "1",
    reason="live model job; set OMN_ALLOW_LIVE_LADDER=1 on a lab host",
)
def test_live_over_limit_draft_unit_is_split_by_the_lab_work_executor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same job as a ``code_draft`` unit: the executor's own loop request carries the interface (AC6, AC7)."""
    for name in set(os.environ) - set(_HOST_ENVIRON):
        monkeypatch.delenv(name)
    for name, value in _HOST_ENVIRON.items():
        monkeypatch.setenv(name, value)
    tree = _tree(tmp_path)
    origin = tmp_path / "origin" / "OmniNode-ai"
    origin.mkdir(parents=True)
    (origin / "textstats.git").symlink_to(tree / ".git")
    sha = subprocess.run(
        ["git", "-C", str(tree), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
        env=scrub_git_location_env(os.environ),
    ).stdout.strip()
    onex = tmp_path / "bin" / "onex"
    onex.parent.mkdir()
    onex.write_text(
        _LIMITED_ONEX.format(python=sys.executable, model=LIMIT_MODEL),
        encoding="utf-8",
    )
    onex.chmod(0o755)
    job_request = _request(tree, str(uuid.uuid4()))
    draft = ModelLabCodeDraft.model_validate(
        {
            key: job_request[key]
            for key in (
                "task",
                "writable_globs",
                "context_paths",
                "checks",
                "max_turns",
                "ticket",
                "code_interface",
            )
        }
        | {"backend_id": LIMIT_MODEL, "max_diff_bytes": 100_000}
    )
    unit = ModelLabWorkUnitRequest(
        work_unit_id=f"omn28244-{uuid.uuid4().hex[:12]}",
        target_host="local",
        repo="OmniNode-ai/textstats",
        commit_sha=sha,
        argv=[str(onex), "code-edit", "run"],
        kind="code_draft",
        lane="omn28244-live",
        timeout_seconds=1500,
        code_draft=draft,
    )
    work_root = tmp_path / "work"
    executor = LocalShellLabWorkExecutor(
        work_root=work_root, url_base=str(tmp_path / "origin")
    )

    done = executor.run(unit, "local")

    print(f"UNIT {done.status} exit={done.exit_code} {done.detail}")
    print("UNIT_LOG " + done.output_tail[-1500:])
    receipts = list(
        (work_root / "state" / unit.work_unit_id).glob("runs/*/loop_receipt.json")
    )
    assert len(receipts) == 1, done.output_tail[-1500:]
    receipt = json.loads(receipts[0].read_text(encoding="utf-8"))
    job = receipt["code_job"]
    print("LIVE_RESULT " + json.dumps(receipt["result"])[:900])
    print("LIVE_CODE_JOB " + json.dumps(job))
    assert job["size_of_work"]["functions_to_write"] == len(NAMES)
    assert job["fit"] == "over"
    assert job["split"]["status"] == "split"
    assert job["split"]["planned_before_turn"] == 1
    assert all(
        part["called_at_ms"] is not None
        and part["called_at_ms"] >= job["split"]["planned_at_ms"]
        for part in job["split"]["parts"]
    )
    assert job["join"]["status"] == "joined", job["join"]
    assert [check["name"] for check in job["parent_checks"]] == ["tests"]
