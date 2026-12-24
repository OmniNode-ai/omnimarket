# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A code job's size of work and its limit from the settings store (OMN-28244 AC1, AC4)."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

import pytest
import yaml

from omnimarket.handlers.code_answer_limits import (
    CODE_ANSWER_LIMITS_OVERLAY_ID,
    read_code_answer_limit,
)
from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore
from omnimarket.models.model_code_job import (
    EnumCodeFit,
    EnumCodeLimitState,
    ModelCodeAnswerLimit,
    ModelCodeInterface,
    ModelCodeName,
)
from omnimarket.nodes.node_routing_complexity_compute.handlers.handler_routing_complexity import (
    HandlerRoutingComplexity,
)
from omnimarket.nodes.node_routing_complexity_compute.models.model_routing_complexity import (
    ModelRoutingClassification,
    ModelRoutingRefusal,
    ModelRoutingRequest,
)

pytestmark = pytest.mark.unit

NODE = Path(__file__).resolve().parents[3] / (
    "src/omnimarket/nodes/node_routing_complexity_compute"
)


def interface(*names: str, model: str = "served-model") -> ModelCodeInterface:
    return ModelCodeInterface(
        model=model,
        summary="a change",
        names=tuple(
            ModelCodeName(
                name=name,
                signature=f"def {name}(value: str) -> str:",
                requirement="Return the value unchanged.",
                node_kind="compute",
                path="src/m.py",
            )
            for name in names
        ),
    )


STORE_SEAM = "omnimarket.handlers.overlay_store.customer_path_settings.declared_store_from_inputs"


def classify(
    code: ModelCodeInterface | None, limit: int | None = None
) -> ModelRoutingClassification:
    """Classify with a settings store that holds ``limit`` for the served model."""
    entry = {"model": "served-model", "expected_answer_tokens": limit}
    store = _stored({"limits": [] if limit is None else [entry]})
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(STORE_SEAM, lambda *_: store)
        result = HandlerRoutingComplexity().handle(
            ModelRoutingRequest(
                prompt="change the module",
                workflow="code_generation",
                code_interface=code,
            )
        )
    assert isinstance(result, ModelRoutingClassification)
    return result


def test_size_of_work_is_computed_from_the_declared_interface() -> None:
    size = classify(interface("a", "b", "c")).size_of_work
    assert size is not None
    assert size.functions_to_write == 3
    assert [item.name for item in size.per_name] == ["a", "b", "c"]
    assert size.expected_answer_tokens == sum(
        item.expected_answer_tokens for item in size.per_name
    )
    assert size.estimator


def test_size_of_work_reads_larger_for_the_whole_than_for_each_part() -> None:
    whole = classify(interface("a", "b", "c")).size_of_work
    assert whole is not None
    for part in (("a",), ("b", "c")):
        size = classify(interface(*part)).size_of_work
        assert size is not None
        assert size.expected_answer_tokens < whole.expected_answer_tokens
        assert size.functions_to_write < whole.functions_to_write


@pytest.mark.parametrize(
    "field",
    [
        "size_of_work",
        "functions_to_write",
        "expected_answer_tokens",
        "answer_token_limit",
    ],
)
@pytest.mark.parametrize("value", [1, None])
def test_size_of_work_supplied_by_the_caller_is_refused_by_field_name(
    field: str, value: int | None
) -> None:
    request = ModelRoutingRequest.model_validate(
        {"prompt": "x", "workflow": "code_generation", field: value}
    )
    result = HandlerRoutingComplexity().handle(request)
    assert isinstance(result, ModelRoutingRefusal)
    assert result.reason == "rubric_input_supplied"
    assert result.fields == (field,)


def test_size_of_work_is_absent_without_a_declared_interface() -> None:
    result = classify(None, limit=1)
    assert result.size_of_work is None
    assert result.limit is None
    assert result.fit is None


def test_limit_from_store_decides_fit() -> None:
    code = interface("a", "b")
    size = classify(code).size_of_work
    assert size is not None
    tokens = size.expected_answer_tokens
    assert classify(code, limit=tokens).fit is EnumCodeFit.FITS
    over = classify(code, limit=tokens - 1)
    assert over.fit is EnumCodeFit.OVER
    assert over.limit is not None
    assert over.limit.expected_answer_tokens == tokens - 1


def test_limit_from_store_missing_reads_unknown_and_never_fits() -> None:
    result = classify(interface("a"), limit=None)
    assert result.limit is not None
    assert result.limit.state is EnumCodeLimitState.UNKNOWN
    assert result.fit is EnumCodeFit.LIMIT_UNKNOWN


class _Silent(InMemoryOverlayStore):
    async def read_current(self, overlay_id: str) -> Mapping[str, object] | None:
        raise ConnectionError("no answer")


class _Holds(InMemoryOverlayStore):
    def __init__(self, document: dict[str, object]) -> None:
        super().__init__()
        self._document = document

    async def read_current(self, overlay_id: str) -> Mapping[str, object] | None:
        if overlay_id != CODE_ANSWER_LIMITS_OVERLAY_ID:
            return None
        return {"document": self._document}


def _stored(document: dict[str, object]) -> InMemoryOverlayStore:
    return _Holds(document)


def test_limit_from_store_reads_the_entry_of_the_served_model() -> None:
    entry = ModelCodeAnswerLimit(model="served-model", expected_answer_tokens=7)
    store = _stored({"limits": [entry.model_dump()]})
    reading = read_code_answer_limit("served-model", {}, store=store)
    assert reading.state is EnumCodeLimitState.STORED
    assert reading.expected_answer_tokens == 7


@pytest.mark.parametrize(
    ("model", "store", "reason"),
    [
        ("served-model", None, "no_record"),
        ("", None, "model_not_declared"),
        ("other-model", _stored({"limits": []}), "no_limit_for_model"),
        ("served-model", _stored({"limits": "many"}), "record_invalid"),
        ("served-model", _Silent(), "store_unanswered"),
    ],
)
def test_limit_from_store_unreadable_is_unknown_with_its_reason(
    model: str, store: InMemoryOverlayStore | None, reason: str
) -> None:
    reading = read_code_answer_limit(model, {}, store=store)
    assert reading.state is EnumCodeLimitState.UNKNOWN
    assert reading.expected_answer_tokens is None
    assert reading.reason == reason


def test_limit_from_store_is_written_in_no_contract() -> None:
    contract = yaml.safe_load((NODE / "contract.yaml").read_text())
    declared = contract["settings"][CODE_ANSWER_LIMITS_OVERLAY_ID]
    assert declared["overlay_id"] == CODE_ANSWER_LIMITS_OVERLAY_ID
    assert not any(isinstance(value, int | float) for value in declared.values())
    assert "default" not in declared
    rubric = yaml.safe_load(
        (NODE / "contracts/task_complexity_rubric.v1.yaml").read_text()
    )
    assert not any("limit" in key for key in rubric["size_of_work"])
    assert ModelCodeAnswerLimit.model_fields["expected_answer_tokens"].is_required()
