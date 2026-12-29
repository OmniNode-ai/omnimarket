# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A change to a handler contract runs the handler routing test before the hand-over.

The test file of the fixture repository stands for the real one: it is green on the base and red
once a node contract of the change is broken. The settings are the node contract's own.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.nodes.node_rsd_handover_check_effect.models.model_rsd_handover_check import (
    EnumHandoverVerdict,
    ModelRsdHandoverCheckResult,
)
from omnimarket.nodes.node_rsd_handover_check_effect.runtime_rsd_handover_check import (
    load_policy,
)
from tests.nodes.node_rsd_handover_check_effect.test_handover_check import (
    _check,
    _contract,
    _policy,
    _repo,
)

pytestmark = pytest.mark.unit

ROUTING_TEST = "tests/test_handler_routing_boot_resolvable.py"
NODE_CONTRACT = "src/omnimarket/nodes/node_x/contract.yaml"
# Green on the base; red when any file under src/ says "broken".
GUARD = (
    "from pathlib import Path\n\n\ndef test_routing():\n"
    '    assert not [p for p in Path("src").rglob("*.*") if "broken" in p.read_text()]\n'
)
VALUE_CHANGED = (
    "from pathlib import Path\n\n\ndef test_value_changed():\n"
    '    assert Path("value.txt").read_text() == "2\\n"\n'
)


def _run(tmp_path: Path, changed: str) -> ModelRsdHandoverCheckResult:
    """The hand-over check of a change that writes one broken file, by the contract's settings."""
    checks = load_policy().repositories["omnimarket"]
    # The change binds evidence of its own, which fails on the base.
    contract = _contract().replace("tests/test_value.py", "tests/test_selected.py")
    root = _repo(
        tmp_path,
        contract=contract,
        selected_test=VALUE_CHANGED,
        base_files={ROUTING_TEST: GUARD, changed: "name: sound\n"},
        change_files={changed: "name: broken\n"},
    )
    # The repository's hooks and commands are not in the fixture repository.
    return _check(
        root,
        policy=_policy(
            checks.model_copy(update={"hooks": (), "commands": {}, "tests": ()})
        ),
    )


def test_a_handler_contract_change_runs_the_routing_test(tmp_path: Path) -> None:
    result = _run(tmp_path, NODE_CONTRACT)

    assert result.verdict is EnumHandoverVerdict.NOT_READY, result
    assert result.item == f"{ROUTING_TEST}::test_routing"


def test_a_change_without_a_handler_contract_does_not_run_it(tmp_path: Path) -> None:
    result = _run(tmp_path, "src/omnimarket/nodes/node_x/notes.txt")

    assert result.verdict is EnumHandoverVerdict.READY, result
