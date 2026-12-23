# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The three record-summary task classes, their frozen bars and their offline dispatch (OMN-27664).

Exemplar: ``test_routing_overlay_bars.py`` (the bars hook's own tests) and
``test_task_type_backend_coverage_omn16442.py`` (offline dispatch coverage).
"""

from __future__ import annotations

import copy
import hashlib
from pathlib import Path

import pytest
import yaml

from omnimarket.handlers.execution_budget_overlay import resolve_execution_budget
from omnimarket.inference.task_class_authority import (
    EnumGatewayExposure,
    TaskClassSelectionError,
    load_task_class_authority,
)
from omnimarket.nodes.node_delegation_routing_overlay_check_compute.models.model_routing_overlay_check import (
    EnumOverlayFindingClass,
)
from omnimarket.nodes.node_delegation_routing_overlay_check_compute.models.model_task_class_bar import (
    ModelTaskClassBar,
)
from omnimarket.nodes.node_delegation_routing_overlay_check_compute.tests import (
    support,
)

pytestmark = pytest.mark.unit

NEW_CLASSES = (
    "record_summary_structured",
    "record_summary_workflow",
    "record_summary_report",
)
_ROOT = Path(__file__).resolve().parents[3]
_CONFIGS = _ROOT / "src" / "omnimarket" / "configs"
_FIXTURES = _ROOT / "tests" / "fixtures" / "delegation"

# sha256 of lines 2425 to 2587 of task_class_contracts.v1.yaml at the merge base
# a9dcc66caf: the `summarization` block, from its key to the line before the
# next class. AC3: it must stay byte-identical.
_SUMMARIZATION_BLOCK_SHA256 = (
    "be35bdd03d0ab5bc6ba7a87b576e7829465db38715bf4611fdfab838e865c97d"
)


def _summarization_block_text() -> str:
    lines = (_CONFIGS / "task_class_contracts.v1.yaml").read_text().splitlines(True)
    start = lines.index("  summarization:\n")
    end = next(
        i
        for i in range(start + 1, len(lines))
        if lines[i].startswith("  ")
        and not lines[i].startswith("   ")
        and lines[i].strip().endswith(":")
        and not lines[i].lstrip().startswith("#")
    )
    return "".join(lines[start:end])


@pytest.mark.parametrize("name", NEW_CLASSES)
def test_class_exists_in_contract_and_bars(name: str) -> None:
    assert name in support.class_names()
    assert name in support.bars(support.overlay())


@pytest.mark.parametrize("name", NEW_CLASSES)
def test_bar_is_fixed_before_any_measurement(name: str) -> None:
    # adequate 40 of 50 is a required bar of 0.8 in the bars file's own shape.
    assert support.bar_body(support.overlay(), name)["required_bar"] == 0.8
    quality_gate = support.contract_class(support.contracts(), name)["quality_gate"]
    assert quality_gate["required_bar"] == 0.8


@pytest.mark.parametrize("name", NEW_CLASSES)
def test_class_is_unmeasured_internal_and_free_text_unreachable(name: str) -> None:
    entry = support.contract_class(support.contracts(), name)
    assert entry["lab_rubric"] == {"verdict": "unmeasured"}
    assert entry["gateway_exposure"] == "internal"
    selection = entry["selection"]
    assert selection["phrases"] == []
    assert "short_prompt" not in selection
    assert "min_words" not in selection


def test_shipped_overlay_check_passes_with_all_three_classes() -> None:
    assert support.check().findings == ()


@pytest.mark.parametrize("name", NEW_CLASSES)
def test_a_deleted_bar_is_bar_missing(name: str) -> None:
    overlay = support.overlay()
    del support.bars(overlay)[name]
    assert (name, EnumOverlayFindingClass.BAR_MISSING) in support.findings(
        support.check(overlay_doc=overlay)
    )


@pytest.mark.parametrize("name", NEW_CLASSES)
def test_an_edited_bar_without_its_hash_is_hash_mismatch(name: str) -> None:
    overlay = support.overlay()
    body = support.bar_body(overlay, name)
    body["required_bar"] = support.other_required_bar(float(body["required_bar"]))
    assert (name, EnumOverlayFindingClass.HASH_MISMATCH) in support.findings(
        support.check(overlay_doc=overlay)
    )


@pytest.mark.parametrize("name", NEW_CLASSES)
def test_frozen_hash_matches(name: str) -> None:
    overlay = support.overlay()
    bar = ModelTaskClassBar.model_validate(support.bar_body(overlay, name))
    assert support.bars(overlay)[name]["bar_hash"] == bar.frozen_hash(name)


def _load(path: Path) -> dict[str, object]:
    return copy.deepcopy(yaml.safe_load(path.read_text()))


@pytest.mark.parametrize("name", NEW_CLASSES)
def test_execution_budget_and_tier_listing_declared(name: str) -> None:
    authority = load_task_class_authority()
    assert (
        authority.execution_budgets[name]
        == authority.execution_budgets["summarization"]
    )
    assert resolve_execution_budget(name, {}).source.endswith(
        "#execution_budgets.summarization"
    )
    tiers = _load(_CONFIGS / "routing_tiers.yaml")["tiers"]
    served = [
        model["backend_id"]
        for tier in tiers
        for model in tier["models"]
        if name in model.get("use_for", ())
    ]
    assert served, f"no tier lists {name}"


@pytest.mark.parametrize("name", NEW_CLASSES)
def test_dispatchable_offline_with_explicit_admission(name: str) -> None:
    authority = load_task_class_authority(_CONFIGS / "task_class_contracts.v1.yaml")
    assert authority.task_classes[name].gateway_exposure is EnumGatewayExposure.INTERNAL
    resolved = authority.resolve_task_type("anything at all", explicit=name)
    assert resolved.task_type == name
    assert authority.execution_budget(name).task_class_timeout_ceiling_seconds > 0


def _recorded_prompts() -> list[str]:
    prompts = [p.read_text(errors="replace") for p in _FIXTURES.rglob("*.txt")]
    prompts += [
        "Summarize the following ledger terminal rows in at most 5 lines.",
        "write up what happened to the lane " + "word " * 130,
        "record summary of a five whys report",
        "record_summary_structured",
        "summarise this workflow result",
    ]
    return prompts


def test_replay_of_recorded_prompts_resolves_to_no_new_class() -> None:
    authority = load_task_class_authority(_CONFIGS / "task_class_contracts.v1.yaml")
    prompts = _recorded_prompts()
    assert len(prompts) > 20  # positive control: the corpus is not empty
    resolved: list[str] = []
    for prompt in prompts:
        try:
            resolved.append(
                authority.resolve_task_type(prompt, explicit=None).task_type
            )
        except TaskClassSelectionError:
            resolved.append("refused")  # a withheld class refusing is not a new class
    assert [r for r in resolved if r in NEW_CLASSES] == []
    # positive control: the replay does resolve prompts to declared classes
    assert "summarization" in resolved


def test_summarization_block_is_byte_identical() -> None:
    block = _summarization_block_text()
    assert hashlib.sha256(block.encode()).hexdigest() == _SUMMARIZATION_BLOCK_SHA256
