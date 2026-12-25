# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28335: the reducers that state nothing about a second run are a list that only shrinks.

A record can arrive twice. A reducer that reads from the bus says what a second run does
with ``descriptor.idempotent`` or a ``failed_delivery`` block. Every one that says neither
is named in the committed list: a new one is refused, an entry whose contract now states
it must leave, and the list may not grow past the merge base's copy. The CI job that runs
this file with full history sets ``SECOND_DELIVERY_BASE_REF``; a shallow checkout without
it holds no merge base, and there the growth rule is exercised on given lists only.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import NamedTuple

import pytest
import yaml
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

pytestmark = [pytest.mark.unit]

REPO_ROOT = Path(__file__).resolve().parents[2]
LIST_PATH = ".onex_ratchets/second_delivery_silent_reducers.txt"
BASE_REF_ENV = "SECOND_DELIVERY_BASE_REF"


class Verdict(NamedTuple):
    added: tuple[str, ...]
    stale: tuple[str, ...]
    grown: tuple[str, ...]


def find_silent_reducers(root: Path) -> tuple[str, ...]:
    """Node names of the reducers on the bus whose contract states nothing."""
    silent: list[str] = []
    for path in (root / "src").rglob("contract.yaml"):
        contract = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(contract, dict):
            continue
        descriptor = contract.get("descriptor") or {}
        kind = f"{contract.get('node_type')} {descriptor.get('node_archetype')}"
        if "reducer" not in kind.lower():
            continue
        if not (contract.get("event_bus") or {}).get("subscribe_topics"):
            continue
        if isinstance(descriptor.get("idempotent"), bool):
            continue
        if "failed_delivery" in contract:
            continue
        silent.append(path.parent.name)
    return tuple(sorted(silent))


def entries(text: str) -> tuple[str, ...]:
    lines = (line.strip() for line in text.splitlines())
    return tuple(line for line in lines if line and not line.startswith("#"))


def judge(
    found: tuple[str, ...],
    listed: tuple[str, ...],
    base: tuple[str, ...] | None,
) -> Verdict:
    """``base`` is None when the merge base has no list, so nothing can have grown."""
    return Verdict(
        added=tuple(sorted(set(found) - set(listed))),
        stale=tuple(sorted(set(listed) - set(found))),
        grown=() if base is None else tuple(sorted(set(listed) - set(base))),
    )


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        text=True,
        check=False,
        env=scrub_git_location_env(os.environ),
    )


def merge_base_list(root: Path, base_ref: str) -> tuple[bool, tuple[str, ...] | None]:
    """(merge base resolved, its copy of the list or None when it has none)."""
    found = _git(root, "merge-base", "HEAD", base_ref)
    if found.returncode != 0:
        return False, None
    shown = _git(root, "show", f"{found.stdout.strip()}:{LIST_PATH}")
    return True, entries(shown.stdout) if shown.returncode == 0 else None


def _committed() -> tuple[str, ...]:
    return entries((REPO_ROOT / LIST_PATH).read_text(encoding="utf-8"))


def _contract(root: Path, node: str, text: str) -> None:
    path = root / "src" / "pkg" / "nodes" / node / "contract.yaml"
    path.parent.mkdir(parents=True)
    path.write_text(text, encoding="utf-8")


_READS = "event_bus: {subscribe_topics: [t]}\n"


def test_second_delivery_list_names_only_the_reducers_that_state_nothing(
    tmp_path: Path,
) -> None:
    reducer = "node_type: REDUCER_GENERIC\n"
    _contract(tmp_path, "node_silent", reducer + _READS)
    _contract(
        tmp_path,
        "node_silent_archetype",
        "descriptor: {node_archetype: reducer}\n" + _READS,
    )
    _contract(
        tmp_path, "node_yes", reducer + _READS + "descriptor: {idempotent: true}\n"
    )
    _contract(
        tmp_path, "node_no", reducer + _READS + "descriptor: {idempotent: false}\n"
    )
    _contract(tmp_path, "node_failed", reducer + _READS + "failed_delivery: {}\n")
    _contract(tmp_path, "node_deaf", reducer)
    _contract(tmp_path, "node_effect", "node_type: EFFECT_GENERIC\n" + _READS)

    assert find_silent_reducers(tmp_path) == ("node_silent", "node_silent_archetype")


def test_second_delivery_list_refuses_a_new_silent_reducer() -> None:
    assert judge(("a", "b"), ("a",), None).added == ("b",)


def test_second_delivery_list_refuses_an_entry_that_now_states_it() -> None:
    assert judge(("a",), ("a", "b"), None).stale == ("b",)


def test_second_delivery_list_refuses_growth_past_the_merge_base() -> None:
    assert judge(("a", "b"), ("a", "b"), ("a",)).grown == ("b",)
    assert judge(("a",), ("a",), ("a", "b")) == Verdict((), (), ())


def test_second_delivery_list_reads_the_merge_base_copy(tmp_path: Path) -> None:
    def commit(text: str) -> None:
        (tmp_path / LIST_PATH).write_text(text, encoding="utf-8")
        _git(tmp_path, "add", "-A")
        identity = ("-c", "user.name=t", "-c", "user.email=t@example.invalid")
        assert _git(tmp_path, *identity, "commit", "-qm", "c").returncode == 0

    (tmp_path / LIST_PATH).parent.mkdir(parents=True)
    assert _git(tmp_path, "init", "-q").returncode == 0
    commit("a\n")
    assert _git(tmp_path, "branch", "base").returncode == 0
    commit("a\nb\n")

    assert merge_base_list(tmp_path, "base") == (True, ("a",))
    assert merge_base_list(tmp_path, "absent") == (False, None)


def test_second_delivery_list_equals_the_tree() -> None:
    listed = _committed()
    verdict = judge(find_silent_reducers(REPO_ROOT), listed, None)

    assert listed == tuple(sorted(set(listed))), "keep the list sorted, one line each"
    assert verdict.added == (), "state descriptor.idempotent in the new contract"
    assert verdict.stale == (), "these contracts state it now: remove their lines"


def test_second_delivery_list_has_not_grown_past_the_merge_base() -> None:
    required = os.environ.get(BASE_REF_ENV)
    resolved, base = merge_base_list(REPO_ROOT, required or "origin/dev")

    assert resolved or not required, f"no merge base with {required}"
    assert judge((), _committed(), base).grown == ()
