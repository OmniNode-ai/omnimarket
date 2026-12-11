# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A PR that only binds tests to an already-merged fix passes, with a stated reason (OMN-20515).

The repo-evidence control used to refuse a contract-only diff with
``control refused: no test-side change``: the bound tests already pass at the
merge base because the fix merged earlier, so the control could never fail and
every bind PR was red by construction. A diff made only of the cited contracts
is a bind-only diff; it passes when every own bound check is verified at the
head, and it states why.
"""

from __future__ import annotations

from omnimarket.nodes.node_dod_verify.services.occ_replay import (
    is_contract_only_diff,
    is_test_only_diff,
    must_fail_control_line,
)

_TICKETS = ("OMN-20515",)
_CONTRACT = "contracts/OMN-20515.yaml"


def _result(status: str) -> dict[str, object]:
    return {
        "status": "verified" if status == "verified" else "failed",
        "checks": [{"evidence_id": "dod-1", "binds_ac": ["AC1"], "status": status}],
    }


def test_contract_only_diff_is_recognised() -> None:
    assert is_contract_only_diff([_CONTRACT], _TICKETS)
    # A source change beside the contract is not a bind-only diff.
    assert not is_contract_only_diff([_CONTRACT, "src/omnimarket/x.py"], _TICKETS)
    # A contract of another ticket is not the cited one.
    assert not is_contract_only_diff(["contracts/OMN-1.yaml"], _TICKETS)
    assert not is_contract_only_diff([], _TICKETS)
    # A contract plus a test is the existing test-only class, not this one.
    assert not is_contract_only_diff([_CONTRACT, "tests/test_x.py"], _TICKETS)
    assert is_test_only_diff([_CONTRACT, "tests/test_x.py"], _TICKETS)


def test_contract_only_bind_with_verified_head_passes_with_reason() -> None:
    line = must_fail_control_line(
        _result("verified"),
        _result("verified"),
        carried_ids=set(),
        test_only=False,
        contract_only=True,
        at_merge_base=True,
    )
    assert line.startswith("passed:")
    assert "CONTRACT_ONLY_BIND" in line
    assert "already-merged" in line


def test_contract_only_bind_without_verified_head_is_refused() -> None:
    line = must_fail_control_line(
        _result("verified"),
        {"status": "failed"},
        carried_ids=set(),
        test_only=False,
        contract_only=True,
        at_merge_base=True,
    )
    assert line.startswith("refused:")


def test_contract_only_bind_carrying_every_item_is_still_refused() -> None:
    line = must_fail_control_line(
        _result("verified"),
        _result("verified"),
        carried_ids={"dod-1"},
        test_only=False,
        contract_only=True,
        at_merge_base=True,
    )
    assert line.startswith("refused:")
    assert "binds no evidence of its own" in line


def test_non_bind_only_diff_with_passing_control_is_still_always_pass() -> None:
    line = must_fail_control_line(
        _result("verified"),
        _result("verified"),
        carried_ids=set(),
        test_only=False,
        contract_only=False,
        at_merge_base=True,
    )
    assert line.startswith("refused:")
    assert "always-pass" in line


def test_control_checkout_paths_keeps_tests_and_cited_contracts() -> None:
    """The base-tree checkout set is the test-side paths plus the cited contracts."""
    from omnimarket.nodes.node_dod_verify.services.occ_replay import (
        control_checkout_paths,
    )

    paths, test_count = control_checkout_paths(
        ["src/omnimarket/x.py", "tests/test_x.py", _CONTRACT, "contracts/OMN-1.yaml"],
        _TICKETS,
    )
    assert paths == ["tests/test_x.py", _CONTRACT]
    assert test_count == 1
    assert control_checkout_paths([_CONTRACT], _TICKETS) == ([_CONTRACT], 0)
    assert control_checkout_paths(["src/omnimarket/x.py"], _TICKETS) == ([], 0)
