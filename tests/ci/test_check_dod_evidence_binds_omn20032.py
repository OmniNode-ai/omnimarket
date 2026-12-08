# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A new or changed dod_evidence item must bind a criterion the contract lists (OMN-20032).

repo-evidence dod-verify refuses an item that binds nothing, or binds a label the contract's
requirements do not list, only after the pull request is open: two lanes lost 53 minutes to it.
src/omnimarket/handlers/dod_evidence_binds_check.py refuses the same item at authoring time (pre-commit hook
and ci.yml lint step). Only items new or changed against the base are judged; an item scoped
``local_done_gate`` stays unbound by design (tests/ci/test_bound_item_not_local_done_gate_omn26882.py).

Exemplar: tests/ci/test_bound_item_not_local_done_gate_omn26882.py.
"""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

import pytest
import yaml
from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)

_ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "check_dod_evidence_binds",
    _ROOT / "src" / "omnimarket" / "handlers" / "dod_evidence_binds_check.py",
)
assert _spec is not None
assert _spec.loader is not None
chk = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = chk
_spec.loader.exec_module(chk)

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
