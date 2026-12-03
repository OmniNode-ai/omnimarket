# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A model-only change may land a file ahead of the open changes that also add it, when the file is byte-identical (OMN-26698).

Four open pull requests (a node, its help step, two more) each add the same model file. A change that adds only that model
file, byte for byte what they add, is the shared type promoted ahead of them (CLAUDE.md: promote shared types, never one node
importing another's model). The guard sets that overlap aside and names the peers; any other overlap still refuses.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from omnimarket.models.model_pr_duplicate_guard import (
    ModelOpenPr,
    ModelPrDuplicateGuardRequest,
    ModelPrDuplicateGuardResult,
)
from omnimarket.nodes.node_pr_duplicate_guard_compute.handlers.handler_pr_duplicate_guard import (
    HandlerPrDuplicateGuard,
)
from omnimarket.nodes.node_pr_duplicate_snapshot_effect.handlers.handler_pr_duplicate_snapshot import (
    parse_diff,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 1, 14, 0, tzinfo=UTC)
REPO = "OmniNode-ai/omnimarket"
MODEL = "src/omnimarket/models/model_lane_work_overlay.py"
NODE_FILE = "src/omnimarket/nodes/node_lane_work_orchestrator/handlers/handler.py"
CONTRACT = "contracts/OMN-26698.yaml"
TIMINGS = "config/test_file_durations.d/tests__unit__models__test_overlay.json"
MODEL_TEST = "tests/unit/models/test_overlay.py"


def added(path: str, body: str) -> str:
    lines = body.splitlines()
    plus = "".join(f"+{line}\n" for line in lines)
    return (
        f"diff --git a/{path} b/{path}\nnew file mode 100644\n--- /dev/null\n"
        f"+++ b/{path}\n@@ -0,0 +1,{len(lines)} @@\n{plus}"
    )


FIELDS = "".join(f"    field_{n}: int = {n}\n" for n in range(10))
MODEL_BODY = "class ModelLaneWorkOverlay:\n" + FIELDS
OTHER_BODY = MODEL_BODY + "    extra: int = 1\n"


def peer(number: int, diff: str, title: str) -> ModelOpenPr:
    return ModelOpenPr(
        number=number,
        head_ref=f"peer-{number}",
        base="dev",
        title=title,
        touch=parse_diff(diff, repo=REPO),
    )


def run(diff: str, peers: tuple[ModelOpenPr, ...]) -> ModelPrDuplicateGuardResult:
    return HandlerPrDuplicateGuard().handle(
        ModelPrDuplicateGuardRequest.model_validate(
            {
                "now": NOW,
                "repo": REPO,
                "head_ref": "omn-26698-overlay-model",
                "base": "dev",
                "title": "OMN-26698: orchestrator overlay model",
                "touch": parse_diff(diff, repo=REPO),
                "open_prs": peers,
            }
        )
    )


def test_model_only_change_byte_identical_in_peers_clears_and_names_them() -> None:
    peers = (
        peer(
            6964,
            added(MODEL, MODEL_BODY) + added(NODE_FILE, "x = 1\n"),
            "OMN-26721: orchestrator node",
        ),
        peer(7063, added(MODEL, MODEL_BODY), "OMN-26700: other work entirely"),
    )
    result = run(added(MODEL, MODEL_BODY), peers)

    assert result.state == "clear"
    assert result.evidence == ()
    joined = " ".join(result.notes)
    assert "omnimarket#6964" in joined
    assert "omnimarket#7063" in joined
    assert "byte-identical" in joined


def test_control_a_model_file_that_differs_from_the_peer_still_refuses() -> None:
    result = run(
        added(MODEL, OTHER_BODY),
        (peer(6964, added(MODEL, MODEL_BODY), "OMN-26721: orchestrator node"),),
    )

    assert result.state == "adopt"
    assert result.adopt_pr == "omnimarket#6964"


def test_control_a_change_that_also_carries_a_node_file_still_refuses() -> None:
    diff = added(MODEL, MODEL_BODY) + added(NODE_FILE, "x = 1\n")
    result = run(
        diff, (peer(6964, added(MODEL, MODEL_BODY), "OMN-26721: orchestrator node"),)
    )

    assert result.state == "adopt"


def test_control_an_identical_non_model_file_still_refuses() -> None:
    result = run(
        added(NODE_FILE, "x = 1\n"),
        (peer(6964, added(NODE_FILE, "x = 1\n"), "OMN-26721: orchestrator node"),),
    )

    assert result.state == "adopt"


def test_model_with_its_contract_test_and_timings_files_still_counts_as_model_only() -> (
    None
):
    """The overlay branch also carries its ticket contract, its test and its timings file."""
    diff = (
        added(MODEL, MODEL_BODY)
        + added(CONTRACT, "ticket_id: OMN-26698\n")
        + added(TIMINGS, "{}\n")
        + added(MODEL_TEST, "def test_x() -> None:\n    pass\n")
    )
    result = run(
        diff,
        (peer(6964, added(MODEL, MODEL_BODY), "OMN-26721: orchestrator node"),),
    )

    assert result.state == "clear"
    assert "omnimarket#6964" in " ".join(result.notes)


def test_control_companion_files_with_a_node_file_still_refuse() -> None:
    diff = (
        added(MODEL, MODEL_BODY)
        + added(CONTRACT, "ticket_id: OMN-26698\n")
        + added(NODE_FILE, "x = 1\n")
    )
    result = run(
        diff,
        (
            peer(
                6964,
                added(MODEL, MODEL_BODY) + added(NODE_FILE, "x = 1\n"),
                "OMN-26721: orchestrator node",
            ),
        ),
    )

    assert result.state == "adopt"
