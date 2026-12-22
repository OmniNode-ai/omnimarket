# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The policy-bound counts and per-merge runner costs over the recorded replay, not over fixture merges.

The pinned 60 merges are replayed against the frozen tree at the file-level closure's stage with the root
conftest edge cut. The replayed snapshot's bound is opened wide, so a selection the bound would send to the
full suite keeps its selected paths and ``HandlerPolicyBound`` can price it. Every test here carries
``policy_bound`` in its name.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from omnimarket.handlers.adapter_test_selection_policy_file import load_policy
from omnimarket.nodes.node_test_selection_selector_compute.adapters.source_in_memory import (
    SourceInMemory,
)
from omnimarket.nodes.node_test_selection_selector_compute.adapters.source_test_files import (
    SourceTestFilesInMemory,
)
from omnimarket.nodes.node_test_selection_selector_compute.handlers.handler_policy_bound import (
    HandlerPolicyBound,
)
from omnimarket.nodes.node_test_selection_selector_compute.handlers.handler_selection_replay import (
    HandlerSelectionReplay,
    read_snapshot_file,
)
from omnimarket.nodes.node_test_selection_selector_compute.models.model_policy_bound import (
    EnumBoundMergeKind,
    ModelBoundMerge,
    ModelPolicyBoundRequest,
    ModelPolicyBoundResult,
)
from omnimarket.nodes.node_test_selection_selector_compute.models.model_selection_baseline_receipt import (
    ModelObservedValue,
)
from omnimarket.nodes.node_test_selection_selector_compute.models.model_selection_replay import (
    EnumReplayKind,
    ModelReplayRequest,
    ModelReplayResult,
    ModelTreeSnapshot,
)

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[3]
MEASUREMENT_PATH = REPO_ROOT / "config" / "test_selection_setup_measurement.json"
# .github/workflows/ci.yml records the whole-tree collection at 86 s on a hosted runner; the collection
# gate is its own job, so it also pays one job setup.
COLLECT_ONLY_SECONDS = 86.0
# Shares over each bound among the replayed merges that have a selection to price. The plan's prototype
# said 17 and 12 of 53 before the replay existed; the replay does not reproduce them.
PRICED_MERGES = 29
OVER_BOUND = {1800.0: 7, 5400.0: 4}


def _measurement() -> dict[str, Any]:
    document: dict[str, Any] = json.loads(MEASUREMENT_PATH.read_text(encoding="utf-8"))
    return document


def _setup_seconds() -> float:
    observed = ModelObservedValue.model_validate(_measurement()["shard_setup_seconds"])
    assert isinstance(observed.value, float)
    return observed.value


@pytest.fixture(scope="module")
def replay() -> tuple[ModelTreeSnapshot, ModelReplayResult]:
    raw = json.loads(
        (REPO_ROOT / "config" / "test_selection_replay_input.json").read_text(
            encoding="utf-8"
        )
    )
    snapshot = read_snapshot_file(
        str(REPO_ROOT), raw.pop("snapshot_path"), raw["snapshot_sha256"]
    )
    wide = snapshot.policy.model_copy(
        update={"narrowed_bound_seconds": 10**9, "max_narrowed_shards": 10**6}
    )
    raw.update(
        stage=3,
        closure={"file_level_closure_stage": 3, "root_conftest_edge": "cut"},
        repo_root=str(REPO_ROOT),
        snapshot=snapshot.model_copy(update={"policy": wide}),
    )
    result = HandlerSelectionReplay().handle(ModelReplayRequest.model_validate(raw))
    assert isinstance(result, ModelReplayResult)
    return snapshot, result


def _is_test_file(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return path.startswith("tests/") and (
        name.startswith("test_") or name.endswith("_test.py")
    )


def _price(
    replay: tuple[ModelTreeSnapshot, ModelReplayResult],
    setup: float,
    collection: float | None = None,
) -> ModelPolicyBoundResult:
    snapshot, result = replay
    merges = tuple(
        ModelBoundMerge(
            sha=d.sha,
            selected_paths=d.selected_paths,
            kind=EnumBoundMergeKind.NARROWED,
        )
        for d in result.decisions
        if d.kind is EnumReplayKind.NARROWED
    )
    handler = HandlerPolicyBound(
        SourceInMemory(snapshot.durations),
        SourceTestFilesInMemory(tuple(p for p in snapshot.files if _is_test_file(p))),
        load_policy(),
    )
    return handler.handle(
        ModelPolicyBoundRequest(
            repo_root=str(REPO_ROOT),
            merges=merges,
            shard_setup_seconds=setup,
            collection_gate_seconds=(
                COLLECT_ONLY_SECONDS + setup if collection is None else collection
            ),
        )
    )


def test_policy_bound_setup_measurement_matches_its_job_rows() -> None:
    document = _measurement()
    rows = sorted(r["job_seconds"] - r["pytest_step_seconds"] for r in document["jobs"])
    observed = document["shard_setup_seconds"]
    assert observed["sample_size"] == len(rows)
    assert observed["value"] == rows[len(rows) // 2]
    assert {r["run_id"] for r in document["jobs"]} == set(observed["source_run_ids"])


def test_policy_bound_counts_over_each_bound_equal_the_replay(
    replay: tuple[ModelTreeSnapshot, ModelReplayResult],
) -> None:
    priced = _price(replay, _setup_seconds())
    by_bound = {option.bound_seconds: option for option in priced.bound_options}
    assert priced.narrowed_merge_count == PRICED_MERGES
    for bound, over in OVER_BOUND.items():
        assert by_bound[bound].merges_over_bound == over
        assert by_bound[bound].merges_under_bound == PRICED_MERGES - over


def test_policy_bound_every_replayed_narrowed_merge_costs_less_than_full(
    replay: tuple[ModelTreeSnapshot, ModelReplayResult],
) -> None:
    priced = _price(replay, _setup_seconds())
    narrowed = [r for r in priced.merge_costs if r.shards is not None]
    assert priced.cost_columns_measured is True
    assert len(narrowed) == PRICED_MERGES - OVER_BOUND[1800.0]
    assert priced.merges_costing_more_than_full == ()


def test_policy_bound_replayed_cost_check_fails_when_setup_outweighs_the_saving(
    replay: tuple[ModelTreeSnapshot, ModelReplayResult],
) -> None:
    # Control: a collection gate longer than the full run must make every narrowed merge cost more.
    priced = _price(replay, _setup_seconds(), collection=100_000.0)
    assert len(priced.merges_costing_more_than_full) == sum(
        r.shards is not None for r in priced.merge_costs
    )
