# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A new or changed dod_evidence item must bind a criterion the contract lists (OMN-20032).

repo-evidence dod-verify refuses an item that binds nothing, or binds a label the contract's
requirements do not list, only after the pull request is open: two lanes lost 53 minutes to it.
src/omnimarket/nodes/node_dod_evidence_binds_check_compute refuses the same item at authoring time (pre-commit hook
and ci.yml lint step). Only items new or changed against the base are judged; an item scoped
``local_done_gate`` stays unbound by design (tests/ci/test_bound_item_not_local_done_gate_omn26882.py).

Exemplar: tests/ci/test_bound_item_not_local_done_gate_omn26882.py.
"""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)

from omnimarket.nodes.node_dod_evidence_binds_check_compute.handlers.handler_dod_evidence_binds_check import (
    HandlerDodEvidenceBindsCheck,
)
from omnimarket.nodes.node_dod_evidence_binds_check_compute.models.model_binds_check import (
    ModelBindsCheckRequest,
)
from omnimarket.nodes.node_dod_evidence_binds_check_compute.runtime_dod_evidence_binds_check import (
    main as runtime_main,
)

_ROOT = Path(__file__).resolve().parents[2]


def _find_violations(head_text: str, base_text: str | None) -> list[str]:
    result = HandlerDodEvidenceBindsCheck().handle(
        ModelBindsCheckRequest(head_text=head_text, base_text=base_text)
    )
    return list(result.violations)


chk = SimpleNamespace(find_violations=_find_violations, main=runtime_main)

REAL = ["OMN-24489", "OMN-25931", "OMN-22525"]


def _doc(ticket: str) -> dict:
    return yaml.safe_load((_ROOT / "contracts" / f"{ticket}.yaml").read_text("utf-8"))


def _text(doc: dict) -> str:
    return yaml.safe_dump(doc, sort_keys=False)


def _first_bound(doc: dict) -> dict:
    return next(i for i in doc["dod_evidence"] if i.get("binds_ac"))


@pytest.mark.parametrize("ticket", REAL)
def test_real_contract_passes_as_new_file(ticket: str) -> None:
    # Positive control: the unbound local_done_gate item is allowed, so a real contract is clean.
    assert chk.find_violations(_text(_doc(ticket)), None) == []


@pytest.mark.parametrize("ticket", REAL)
def test_new_item_with_empty_binds_is_refused(ticket: str) -> None:
    doc = _doc(ticket)
    item = _first_bound(doc)
    item["binds_ac"] = []
    found = chk.find_violations(_text(doc), None)
    assert [v for v in found if item["id"] in v and "empty binds_ac" in v]


@pytest.mark.parametrize("ticket", REAL)
def test_new_item_with_missing_binds_key_is_refused(ticket: str) -> None:
    doc = _doc(ticket)
    item = _first_bound(doc)
    del item["binds_ac"]
    assert [v for v in chk.find_violations(_text(doc), None) if item["id"] in v]


@pytest.mark.parametrize("ticket", REAL)
def test_new_item_with_unlisted_label_is_refused(ticket: str) -> None:
    doc = _doc(ticket)
    item = _first_bound(doc)
    item["binds_ac"] = ["AC99"]
    found = chk.find_violations(_text(doc), None)
    assert [v for v in found if item["id"] in v and "AC99" in v]


@pytest.mark.parametrize("ticket", REAL)
def test_changed_item_is_refused_but_unchanged_item_is_carried(ticket: str) -> None:
    base = _doc(ticket)
    head = _doc(ticket)
    broken = _first_bound(head)
    broken["binds_ac"] = ["AC99"]
    # Same broken item on both sides: carried unchanged, not judged.
    assert chk.find_violations(_text(head), _text(head)) == []
    # Base holds the good item, head changes it to a bad one: judged and refused.
    assert chk.find_violations(_text(head), _text(base))


def test_unbound_local_done_gate_item_is_allowed_but_other_unbound_is_not() -> None:
    doc = {
        "requirements": [{"id": "r", "acceptance": [{"id": "AC1", "statement": "s"}]}],
        "dod_evidence": [
            {"id": "a", "execution_scope": "local_done_gate", "checks": []},
            {"id": "b", "checks": []},
        ],
    }
    found = chk.find_violations(_text(doc), None)
    assert len(found) == 1
    assert "b" in found[0]


def test_main_reads_base_from_git_and_exits_nonzero(tmp_path: Path) -> None:
    import subprocess

    def git(*a: str) -> None:
        subprocess.run(
            ["git", "-C", str(tmp_path), *a],
            check=True,
            capture_output=True,
            env=scrub_git_location_env(os.environ),
        )

    git("init", "-q")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    contracts = tmp_path / "contracts"
    contracts.mkdir()
    good = _doc("OMN-22525")
    (contracts / "OMN-1.yaml").write_text(_text(good), "utf-8")
    git("add", ".")
    git("commit", "-q", "-m", "base")
    bad = _doc("OMN-22525")
    _first_bound(bad)["binds_ac"] = []
    (contracts / "OMN-1.yaml").write_text(_text(bad), "utf-8")
    assert (
        chk.main(
            ["--root", str(tmp_path), "--base-ref", "HEAD", "contracts/OMN-1.yaml"]
        )
        == 1
    )
    (contracts / "OMN-1.yaml").write_text(_text(good), "utf-8")
    assert (
        chk.main(
            ["--root", str(tmp_path), "--base-ref", "HEAD", "contracts/OMN-1.yaml"]
        )
        == 0
    )


def _retired_label_contract(with_supersede: bool) -> dict:
    retiring: dict = {
        "id": "dod-new",
        "binds_ac": ["AC1"],
        "checks": [{"check_type": "test_passes", "check_value": "uv run pytest x -q"}],
    }
    if with_supersede:
        retiring["supersedes_ac_binding"] = [
            {
                "item": "dod-old",
                "label": "AC3",
                "reason_kind": "no_longer_applicable",
                "reason": "The ticket no longer lists AC3.",
            }
        ]
    return {
        "requirements": [{"acceptance": [{"id": "AC1"}]}],
        "dod_evidence": [
            {
                "id": "dod-old",
                "binds_ac": ["AC3"],
                "checks": [
                    {"check_type": "test_passes", "check_value": "uv run pytest y -q"}
                ],
            },
            retiring,
        ],
    }


def test_label_retired_by_supersedes_is_not_refused_when_base_is_unreadable() -> None:
    # CI reads no base version (shallow checkout): every item looks new, and an item whose
    # label another item retires through supersedes_ac_binding must still pass.
    doc = _retired_label_contract(with_supersede=True)
    assert chk.find_violations(_text(doc), None) == []


def test_unlisted_label_without_a_supersede_is_still_refused() -> None:
    # Control: the same contract with no supersedes entry is refused.
    doc = _retired_label_contract(with_supersede=False)
    found = chk.find_violations(_text(doc), None)
    assert [v for v in found if "dod-old" in v and "AC3" in v]


def _probe_contract(check_type: str) -> dict:
    return {
        "requirements": [{"acceptance": [{"id": "AC1"}]}],
        "dod_evidence": [
            {
                "id": "dod-deploy-probe",
                "checks": [{"check_type": check_type, "check_value": "gh api x"}],
            }
        ],
    }


def test_unbound_command_item_is_a_deploy_probe_and_is_admitted() -> None:
    # deploy-gate demands a hosted probe that binds no criterion (a bound item needs pytest evidence).
    # The probe is exempt per item; beside one bound item the diff is clean (OMN-19998 refuses
    # a diff of only exempt items: tests/ci/test_dod_evidence_binds_hosted_omn19998.py).
    doc = _probe_contract("command")
    doc["dod_evidence"].append(
        {
            "id": "dod-bound",
            "binds_ac": ["AC1"],
            "checks": [
                {"check_type": "test_passes", "check_value": "uv run pytest x -q"}
            ],
        }
    )
    assert chk.find_violations(_text(doc), None) == []


def test_unbound_test_item_is_still_refused() -> None:
    # Control: only a command item is a deploy probe; an unbound test_passes item is refused.
    found = chk.find_violations(_text(_probe_contract("test_passes")), None)
    assert [v for v in found if "dod-deploy-probe" in v]


def test_merge_commit_judges_only_the_pull_request_change_not_a_moved_base(
    tmp_path: Path,
) -> None:
    import subprocess

    def git(*a: str) -> None:
        subprocess.run(
            ["git", "-C", str(tmp_path), *a],
            check=True,
            capture_output=True,
            env=scrub_git_location_env(os.environ),
        )

    git("init", "-q", "-b", "dev")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    contracts = tmp_path / "contracts"
    contracts.mkdir()
    (contracts / "OMN-1.yaml").write_text(_text(_doc("OMN-22525")), "utf-8")
    git("add", ".")
    git("commit", "-q", "-m", "base")
    git("tag", "base")
    git("checkout", "-q", "-b", "pr")
    (tmp_path / "other.txt").write_text("pr", "utf-8")
    git("add", ".")
    git("commit", "-q", "-m", "pr change")
    git("checkout", "-q", "dev")
    moved = _doc("OMN-22525")
    _first_bound(moved)["binds_ac"] = []
    (contracts / "OMN-1.yaml").write_text(_text(moved), "utf-8")
    git("commit", "-qam", "dev moves on")
    git("merge", "-q", "--no-ff", "-m", "merge", "pr")
    assert chk.main(["--root", str(tmp_path), "--base-ref", "base"]) == 0


def test_merge_in_progress_judges_the_staged_merge_against_the_merged_in_side(
    tmp_path: Path,
) -> None:
    # The pre-commit hook runs with --base-ref HEAD while ``git merge origin/dev`` waits for its
    # commit: the contracts dev brought in are dev's, not this branch's change (OMN-20032).
    import subprocess

    def git(*a: str) -> None:
        subprocess.run(
            ["git", "-C", str(tmp_path), *a],
            check=True,
            capture_output=True,
            env=scrub_git_location_env(os.environ),
        )

    git("init", "-q", "-b", "dev")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    contracts = tmp_path / "contracts"
    contracts.mkdir()
    (contracts / "OMN-1.yaml").write_text(_text(_doc("OMN-22525")), "utf-8")
    git("add", ".")
    git("commit", "-q", "-m", "base")
    git("checkout", "-q", "-b", "pr")
    (tmp_path / "other.txt").write_text("pr", "utf-8")
    git("add", ".")
    git("commit", "-q", "-m", "pr change")
    git("checkout", "-q", "dev")
    moved = _doc("OMN-22525")
    _first_bound(moved)["binds_ac"] = []
    (contracts / "OMN-1.yaml").write_text(_text(moved), "utf-8")
    git("commit", "-qam", "dev moves on")
    git("checkout", "-q", "pr")
    git("merge", "-q", "--no-commit", "--no-ff", "dev")
    assert chk.main(["--root", str(tmp_path), "--base-ref", "HEAD"]) == 0


def test_merge_in_progress_still_refuses_the_branchs_own_unbound_item(
    tmp_path: Path,
) -> None:
    # Control: a branch's own unbound item staged alongside the merge is still refused.
    import subprocess

    def git(*a: str) -> None:
        subprocess.run(
            ["git", "-C", str(tmp_path), *a],
            check=True,
            capture_output=True,
            env=scrub_git_location_env(os.environ),
        )

    git("init", "-q", "-b", "dev")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    contracts = tmp_path / "contracts"
    contracts.mkdir()
    (contracts / "OMN-1.yaml").write_text(_text(_doc("OMN-22525")), "utf-8")
    git("add", ".")
    git("commit", "-q", "-m", "base")
    git("checkout", "-q", "-b", "pr")
    (tmp_path / "other.txt").write_text("pr", "utf-8")
    git("add", ".")
    git("commit", "-q", "-m", "pr change")
    git("checkout", "-q", "dev")
    (tmp_path / "dev.txt").write_text("dev", "utf-8")
    git("add", ".")
    git("commit", "-q", "-m", "dev moves on")
    git("checkout", "-q", "pr")
    git("merge", "-q", "--no-commit", "--no-ff", "dev")
    bad = _doc("OMN-22525")
    _first_bound(bad)["binds_ac"] = []
    (contracts / "OMN-1.yaml").write_text(_text(bad), "utf-8")
    assert chk.main(["--root", str(tmp_path), "--base-ref", "HEAD"]) == 1
