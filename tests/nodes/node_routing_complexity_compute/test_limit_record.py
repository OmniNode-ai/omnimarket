# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The measured limit says which stored revision it came from (OMN-28659 AC1, AC2).

The store is faked at the process's declared-store seam, so every test drives the public measuring callers.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from omnimarket.handlers.overlay_store import customer_path_settings
from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore
from omnimarket.models.model_code_job import (
    EnumCodeFit,
    EnumCodeLimitState,
    ModelCodeInterface,
    ModelCodeLimitReading,
    ModelCodeMeasure,
    ModelCodeName,
)
from omnimarket.models.overlay_store.model_overlay_store import (
    ModelOverlayStoreRecord,
    document_digest,
)
from omnimarket.nodes.node_delegated_code_edit_orchestrator.handlers.code_job import (
    plan_code_job,
)
from omnimarket.nodes.node_delegated_code_edit_orchestrator.models.model_code_job_record import (
    ModelCodeJobRecord,
)
from omnimarket.nodes.node_routing_complexity_compute.handlers.code_size import (
    measure_code_job,
    packaged_size_rule,
)
from omnimarket.nodes.node_routing_complexity_compute.handlers.handler_routing_complexity import (
    HandlerRoutingComplexity,
)
from omnimarket.nodes.node_routing_complexity_compute.models.model_routing_complexity import (
    ModelRoutingClassification,
    ModelRoutingRequest,
)
from tests.nodes.node_delegated_code_edit_orchestrator.test_handler_delegated_code_edit_orchestrator import (
    _request,
)

pytestmark = pytest.mark.unit

OVERLAY = "code_answer_size_limits"


def _document(limit: int) -> dict[str, object]:
    return {"limits": [{"model": "served-model", "expected_answer_tokens": limit}]}


def _record(limit: int = 100_000, revision: int = 4) -> dict[str, object]:
    """A record shaped as the store gives it: it names its overlay, revision and digest."""
    document = _document(limit)
    return {
        "overlay_id": OVERLAY,
        "revision": revision,
        "digest": document_digest(document),
        "document": document,
    }


class _Store(InMemoryOverlayStore):
    """Hands out the given records in turn, the last one again after that, and counts the reads."""

    def __init__(self, *records: Mapping[str, object] | None) -> None:
        super().__init__()
        self._records = records
        self.reads = 0

    async def read_current(self, overlay_id: str) -> Mapping[str, object] | None:
        record = self._records[min(self.reads, len(self._records) - 1)]
        self.reads += 1
        return record


def _interface() -> ModelCodeInterface:
    return ModelCodeInterface(
        model="served-model",
        summary="a change",
        names=(
            ModelCodeName(
                name="first",
                signature="def first() -> int:",
                requirement="Return one.",
                node_kind="compute",
                path="src/m.py",
            ),
        ),
    )


def _declare(patch: pytest.MonkeyPatch, store: InMemoryOverlayStore) -> None:
    patch.setattr(
        customer_path_settings, "declared_store_from_inputs", lambda *_: store
    )


def _measure(
    patch: pytest.MonkeyPatch, store: InMemoryOverlayStore
) -> ModelCodeMeasure:
    _declare(patch, store)
    return measure_code_job(_interface(), packaged_size_rule())


def _assert_refused(measure: ModelCodeMeasure) -> None:
    assert measure.limit.state is EnumCodeLimitState.UNKNOWN
    assert measure.limit.reason == "record_invalid"
    assert measure.fit is EnumCodeFit.LIMIT_UNKNOWN
    assert measure.limit.expected_answer_tokens is None
    assert measure.limit.model_dump().get("revision") is None
    assert measure.limit.model_dump().get("digest") is None


@pytest.mark.parametrize("revision", [0, 4])
def test_code_limit_revision_and_digest_come_from_the_record(
    monkeypatch: pytest.MonkeyPatch, revision: int
) -> None:
    record = _record(revision=revision)
    measure = _measure(monkeypatch, _Store(record))
    reading = measure.limit.model_dump()
    assert reading.get("revision") == revision
    assert reading.get("digest") == record["digest"]
    assert measure.limit.reason == ""
    assert measure.fit is EnumCodeFit.FITS


def test_code_limit_revision_is_taken_in_the_one_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first, second = _record(limit=1, revision=1), _record(limit=2, revision=2)
    store = _Store(first, second)
    measure = _measure(monkeypatch, store)
    assert store.reads == 1
    reading = measure.limit.model_dump()
    assert (reading.get("expected_answer_tokens"), reading.get("revision")) == (1, 1)
    assert reading.get("digest") == first["digest"]


@pytest.mark.parametrize(
    "record",
    [
        {"document": _document(100_000)},
        {"overlay_id": OVERLAY, "document": _document(100_000)},
        {
            "overlay_id": OVERLAY,
            "digest": document_digest(_document(100_000)),
            "document": _document(100_000),
        },
        {"revision": 4, "document": _document(100_000)},
    ],
    ids=["document_only", "no_revision", "digest_without_revision", "unnamed"],
)
def test_code_limit_revision_absent_keeps_the_limit(
    monkeypatch: pytest.MonkeyPatch, record: Mapping[str, object]
) -> None:
    measure = _measure(monkeypatch, _Store(record))
    assert measure.limit.state is EnumCodeLimitState.STORED
    assert measure.limit.expected_answer_tokens == 100_000
    assert measure.limit.reason == ""
    assert measure.fit is EnumCodeFit.FITS
    assert measure.limit.model_dump()["revision"] is None
    assert measure.limit.model_dump()["digest"] is None


@pytest.mark.parametrize(
    ("store", "reason"),
    [
        (_Store(None), "no_record"),
        (_Store({**_record(), "document": {"limits": []}}), "record_invalid"),
    ],
    ids=["no_record", "digest_of_another_document"],
)
def test_code_limit_revision_is_never_on_an_unknown_reading(
    monkeypatch: pytest.MonkeyPatch, store: InMemoryOverlayStore, reason: str
) -> None:
    reading = _measure(monkeypatch, store).limit.model_dump()
    assert reading["reason"] == reason
    assert reading.get("revision") is None
    assert reading.get("digest") is None


def test_code_limit_revision_of_a_model_without_a_limit_is_not_given(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    document: dict[str, object] = {"limits": []}
    record = {**_record(), "document": document, "digest": document_digest(document)}
    reading = _measure(monkeypatch, _Store(record)).limit.model_dump()
    assert reading["reason"] == "no_limit_for_model"
    assert reading["revision"] is None
    assert reading["digest"] is None


def test_code_limit_revision_older_serialized_answers_still_load() -> None:
    older = {"state": "stored", "model": "served-model", "expected_answer_tokens": 7}
    reading = ModelCodeLimitReading.model_validate(older)
    assert reading.model_dump()["revision"] is None
    assert reading.model_dump()["digest"] is None


@pytest.mark.parametrize(
    "fields",
    [
        {"revision": 1, "digest": "a" * 64},
        {"revision": 1},
        {"digest": "a" * 64},
    ],
    ids=["both", "revision", "digest"],
)
def test_code_limit_revision_on_a_serialized_unknown_reading_is_refused(
    fields: dict[str, object],
) -> None:
    base = {"state": "unknown", "model": "served-model", "reason": "no_record"}
    ModelCodeLimitReading.model_validate(base)
    with pytest.raises(ValidationError, match="revision and digest come together"):
        ModelCodeLimitReading.model_validate({**base, **fields})


@pytest.mark.parametrize("fields", [{"revision": 1}, {"digest": "a" * 64}])
def test_code_limit_revision_and_digest_are_given_together(
    fields: dict[str, object],
) -> None:
    base = {"state": "stored", "model": "served-model", "expected_answer_tokens": 7}
    with pytest.raises(ValidationError, match="revision and digest come together"):
        ModelCodeLimitReading.model_validate({**base, **fields})


def test_code_limit_revision_reaches_both_answers_and_no_new_top_level_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    record = _record(limit=1, revision=9)
    _declare(monkeypatch, _Store(record))
    interface = _interface()
    classified = HandlerRoutingComplexity().handle(
        ModelRoutingRequest(
            prompt="change the module",
            workflow="code_generation",
            code_interface=interface,
        )
    )
    assert isinstance(classified, ModelRoutingClassification)
    planned, _units = plan_code_job(_request(code_interface=interface), at_ms=0)
    for answer in (classified.model_dump(), planned.model_dump()):
        assert answer["limit"].get("revision") == 9
        assert answer["limit"].get("digest") == record["digest"]
    assert set(classified.model_dump()) == {
        "status",
        "classification",
        "size_of_work",
        "limit",
        "fit",
    }
    assert "revision" not in ModelCodeJobRecord.model_fields
    assert "digest" not in ModelCodeJobRecord.model_fields


@pytest.mark.parametrize(
    "change",
    [
        {"revision": -1},
        {"revision": "4"},
        {"revision": 4.0},
        {"revision": True},
        {"revision": None},
        {"digest": None},
        {"digest": "0" * 64},
        {"digest": document_digest(_document(3))},
        {"overlay_id": "another_overlay"},
    ],
    ids=[
        "negative_revision",
        "text_revision",
        "float_revision",
        "boolean_revision",
        "null_revision",
        "null_digest",
        "wrong_digest",
        "digest_of_another_document",
        "another_overlay_identical_document",
    ],
)
def test_code_limit_record_identity_refuses_a_record_that_does_not_fit(
    monkeypatch: pytest.MonkeyPatch, change: dict[str, object]
) -> None:
    _assert_refused(_measure(monkeypatch, _Store({**_record(), **change})))


def test_code_limit_record_identity_refuses_a_missing_digest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    record = _record()
    del record["digest"]
    _assert_refused(_measure(monkeypatch, _Store(record)))


def test_code_limit_record_identity_refuses_a_wrong_digest_without_a_revision(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    record = _record()
    del record["revision"]
    record["digest"] = "0" * 64
    _assert_refused(_measure(monkeypatch, _Store(record)))


def test_code_limit_store_answer_is_what_the_reading_says(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The record is written and answered by a store class, not by hand: the four values are the store's own."""
    document = _document(100_000)
    store = InMemoryOverlayStore()
    asyncio.run(
        store.adopt_version(
            ModelOverlayStoreRecord(
                overlay_id=OVERLAY,
                digest=document_digest(document),
                document=document,
                source_ref="test",
                loaded_by="test",
                loaded_at=datetime(2026, 1, 1, tzinfo=UTC),
                revision=3,
            )
        )
    )
    answer = asyncio.run(store.read_current(OVERLAY))
    assert answer is not None
    reading = _measure(monkeypatch, store).limit
    assert reading.model == "served-model"
    assert reading.expected_answer_tokens == 100_000
    said = reading.model_dump()
    assert said.get("revision") == answer["revision"] == 3
    assert said.get("digest") == answer["digest"]
