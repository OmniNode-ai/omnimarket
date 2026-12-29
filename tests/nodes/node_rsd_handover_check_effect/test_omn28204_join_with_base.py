# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A base that moved since the merge base: the check reads head merged with its tip (OMN-28204)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.nodes.node_rsd_handover_check_effect.handlers import (
    handler_rsd_handover_check as handler_module,
)
from omnimarket.nodes.node_rsd_handover_check_effect.runtime_rsd_handover_check import (
    load_policy,
)
from tests.nodes.node_rsd_handover_check_effect.test_handover_check import (
    FAILS,
    PASSES,
    PYTEST,
    _check,
    _checks,
    _contract,
    _git,
    _policy,
    _ran,
    _repo,
    _Ticket,
    _write,
)
from tests.nodes.node_rsd_handover_check_effect.test_handover_delivers_differs import (
    HOST,
    LANE,
    ORIGIN,
    OTHER,
    OWN,
    TWO,
    _both_bound,
    _claim,
    _entries,
    _passes_naming,
    _says,
    _Stored,
)

pytestmark = pytest.mark.unit

# Green on the base tip, red once the change's "2" is in the tree.
_NEEDS_OLD_VALUE = 'def test_it():\n    assert open("value.txt").read() == "1\\n"\n'


def _move_base(root: Path, files: dict[str, str]) -> None:
    """Commit and push ``files`` on dev, then go back to the change."""
    _git(root, "switch", "-q", "dev")
    for rel, text in files.items():
        _write(root, rel, text)
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "dev moves")
    _git(root, "push", "-q", "origin", "dev")
    _git(root, "switch", "-q", "change")


def test_a_red_only_the_merged_tree_shows_is_not_ready(tmp_path: Path) -> None:
    root = _repo(tmp_path, contract=_contract())
    _move_base(root, {"tests/gates/test_dev.py": _NEEDS_OLD_VALUE})

    result = _check(root)

    assert result.line == (
        "RSD-HANDOVER NOT-READY item=tests/gates/test_dev.py::test_it"
    ), result
    assert any("merged with the base tip" in note for note in result.notes)


def test_a_merge_conflict_is_not_ready_and_names_the_files(tmp_path: Path) -> None:
    root = _repo(tmp_path, contract=_contract())
    _move_base(root, {"value.txt": "3\n"})

    result = _check(root)

    assert result.line == "RSD-HANDOVER NOT-READY item=merge-conflict:value.txt", result
    assert result.tail == "value.txt"


def test_a_moved_base_that_stays_green_is_ready_and_leaves_the_job_tree(
    tmp_path: Path,
) -> None:
    counter = tmp_path / "runs.txt"
    count = f"open({str(counter)!r}, 'a').write('x')"
    policy = _policy(_checks(commands={"counted": ["{python}", "-c", count]}))
    root = _repo(tmp_path, contract=_contract())
    _move_base(root, {"other.txt": "dev\n"})

    first = _check(root, policy=policy)
    second = _check(root, policy=policy)

    assert first.line == second.line == "RSD-HANDOVER READY", (first, second)
    assert counter.read_text() == "x", "what passed on the merged tree is taken over"
    assert not (root / "other.txt").exists()
    _move_base(root, {"other.txt": "dev again\n"})
    assert _check(root, policy=policy).line == "RSD-HANDOVER READY"
    assert counter.read_text() == "xx", "a base that moved again takes nothing over"
    listed = subprocess.run(
        ["git", "-C", str(root), "worktree", "list"],
        capture_output=True,
        text=True,
        check=True,
        env=scrub_git_location_env(os.environ),
    )
    assert len(listed.stdout.splitlines()) == 1, "the scratch trees are removed"


def test_a_red_the_base_tip_shows_too_is_not_counted(tmp_path: Path) -> None:
    root = _repo(tmp_path, contract=_contract())
    _move_base(root, {"tests/gates/test_dev.py": FAILS})

    result = _check(root)

    assert result.line == "RSD-HANDOVER READY", result
    assert "tests/gates/test_dev.py::test_it: red on the base too" in _ran(result)


def test_an_unmoved_base_merges_nothing(tmp_path: Path) -> None:
    result = _check(
        _repo(tmp_path, contract=_contract(), base_files={"keep.txt": PASSES})
    )

    assert result.line == "RSD-HANDOVER READY", result
    assert not any("merged with the base tip" in note for note in result.notes)


def test_omnibase_infra_runs_the_test_that_every_contract_binds_every_criterion() -> (
    None
):
    assert (
        "tests/ci/test_repo_evidence_caller_workflow_omn20073.py"
        "::test_every_repo_contract_binds_every_criterion"
    ) in load_policy().repositories["omnibase_infra"].tests


def test_criteria_drift_is_read_from_the_job_tree_when_the_base_moved(
    tmp_path: Path,
) -> None:
    """The job's contract is judged against the merge base, whatever dev's says since."""
    ac1 = '        statement: "AC1: the file holds the value"\n'
    # The ticket has dropped AC3 since the branch point, and dev swaps it for AC2.
    base = (
        _contract(delivers="[]")
        .replace(
            ac1,
            ac1 + '      - id: "AC3"\n        statement: "AC3: the third behaviour"\n',
        )
        .replace('binds_ac: ["AC1"]', 'binds_ac: ["AC1", "AC3"]')
    )
    dev_contract = base.replace("AC3", "AC2").replace("third", "second")
    changed = base + (
        '  - id: "dod-fixture-change"\n    description: "the change"\n'
        '    source: "manual"\n    binds_ac: ["AC1"]\n    checks:\n'
        '      - check_type: "test_passes"\n'
        f'        check_value: "{PYTEST} tests/test_selected.py -q"\n'
        '        cwd: "."\n'
    )
    selected_test = 'def test_it():\n    assert open("value.txt").read() == "2\\n"\n'
    root = _repo(
        tmp_path,
        base_files={"contracts/OMN-1.yaml": base},
        change_files={"contracts/OMN-1.yaml": changed},
        selected_test=selected_test,
    )
    _move_base(root, {"contracts/OMN-1.yaml": dev_contract})

    result = _check(
        root,
        ticket=_Ticket("AC1: the file holds the value", "AC2: the second behaviour"),
    )

    assert result.line == (
        "RSD-HANDOVER NOT-READY item=contracts/OMN-1.yaml:criteria-drift:added=AC2"
    ), result
    assert any("merged with the base tip" in note for note in result.notes), result


def test_the_delivers_list_is_read_from_the_job_tree_when_the_base_moved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The job's own list is compared, and what it names elsewhere stays on the line."""
    bound = 'binds_ac: ["AC1"]\n'
    base = _both_bound('["AC1"]').replace(bound, bound + _entries(("AC2", OTHER)))
    changed = base.replace("the value test passes", "the change")
    root = _repo(
        tmp_path,
        base_files={"contracts/OMN-1.yaml": base},
        change_files={"contracts/OMN-1.yaml": changed},
    )
    # Dev now delivers both, so the merged contract differs from the job's on this line.
    listed = 'delivers: ["AC1"]'
    _move_base(
        root,
        {"contracts/OMN-1.yaml": base.replace(listed, 'delivers: ["AC1", "AC2"]')},
    )
    _git(root, "remote", "set-url", "origin", ORIGIN)
    monkeypatch.setenv("ONEX_LANE", LANE)
    monkeypatch.setenv("ONEX_LEDGER_HOST_NAME", HOST)
    monkeypatch.setattr(
        handler_module,
        "read_job_rows",
        _Stored([_claim("AC1,AC2", stored=True, pr=OWN)]),
    )

    result = _check(root, ticket=_Ticket(*TWO))

    _passes_naming(result, _says("AC2", OTHER))
    assert any("merged with the base tip" in note for note in result.notes), result
