# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC4 to AC6 of OMN-27664: absent means no summaries, versioned and authorized store, lab first twice."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from omnimarket.models.record_summary.model_record_summary_policy import (
    ModelRecordSummaryPolicyDocument,
    unclassified_fields,
)
from omnimarket.nodes.node_record_summary_policy_effect.models.model_record_summary_policy_io import (
    EnumPolicyOutcome,
    ModelRecordSummaryPolicyRequest,
)
from omnimarket.nodes.node_record_summary_policy_effect.models.model_record_summary_policy_ports import (
    ModelStoredPolicyRow,
)

from .support import (
    CLOUD_BACKEND,
    OPERATOR,
    PROMOTION,
    SAFETY,
    FakeClient,
    bind_client,
    document,
    document_dict,
    handler,
    write,
)

pytestmark = pytest.mark.unit


def _resolve(
    h, kind="zz-kind-structured", consumer="zz-consumer", length=1000, client=None
):  # type: ignore[no-untyped-def]
    bind_client(h, client)
    return h.handle(
        ModelRecordSummaryPolicyRequest.model_validate(
            {
                "operation": "resolve",
                "kind": kind,
                "consumer": consumer,
                "record_text": "x" * length,
            }
        )
    )


# AC4 -------------------------------------------------------------------------
def test_missing_policy_reads_policy_absent_and_makes_no_client_call() -> None:
    h, _ = handler()
    client = FakeClient()
    read = h.handle(
        ModelRecordSummaryPolicyRequest.model_validate({"operation": "read"})
    )
    assert read.outcome is EnumPolicyOutcome.POLICY_ABSENT
    assert read.document is None
    assert _resolve(h, client=client).outcome is EnumPolicyOutcome.POLICY_ABSENT
    assert client.calls == []


def test_present_policy_dispatches_one_call_so_the_zero_is_not_vacuous() -> None:
    h, _ = handler()
    assert write(h, document()).outcome is EnumPolicyOutcome.WRITTEN
    client = FakeClient()
    result = _resolve(h, client=client)
    assert result.outcome is EnumPolicyOutcome.DISPATCHED
    assert len(client.calls) == 1


def test_wrong_environment_document_is_not_read() -> None:
    h, store = handler()
    doc = document(environment="prod")
    store.rows.append(
        ModelStoredPolicyRow(
            revision=1,
            behavior_hash=doc.behavior_hash(),
            document_json=doc.model_dump_json(),
            written_by="x",
        )
    )
    read = h.handle(
        ModelRecordSummaryPolicyRequest.model_validate({"operation": "read"})
    )
    assert read.outcome is EnumPolicyOutcome.WRONG_ENVIRONMENT
    assert read.document is None


# AC5 -------------------------------------------------------------------------
def test_write_then_read_round_trip_keeps_revision_and_behavior_hash() -> None:
    h, store = handler()
    receipt = write(h, document())
    assert receipt.outcome is EnumPolicyOutcome.WRITTEN
    assert receipt.revision == 1
    read = h.handle(
        ModelRecordSummaryPolicyRequest.model_validate({"operation": "read"})
    )
    assert (read.revision, read.behavior_hash) == (
        receipt.revision,
        receipt.behavior_hash,
    )
    # a second reader parses the stored text and derives the same hash
    reparsed = ModelRecordSummaryPolicyDocument.model_validate_json(
        store.rows[0].document_json
    )
    assert reparsed.behavior_hash() == receipt.behavior_hash


def test_stale_expected_revision_is_refused_with_zero_rows_changed() -> None:
    h, store = handler()
    assert (
        write(h, document(), expected_revision=0).outcome is EnumPolicyOutcome.WRITTEN
    )
    before = [r.model_copy() for r in store.rows]
    stale = write(h, document(stage="advisory"), expected_revision=0)
    assert stale.outcome is EnumPolicyOutcome.REFUSED_STALE_REVISION
    assert store.rows == before
    ok = write(h, document(stage="advisory"), expected_revision=1)
    assert (ok.outcome, ok.revision) == (EnumPolicyOutcome.WRITTEN, 2)


def test_concurrent_insert_of_the_same_revision_is_refused_by_the_store_key() -> None:
    h, store = handler()
    write(h, document())
    doc = document()
    assert (
        store.insert(
            ModelStoredPolicyRow(
                revision=1, behavior_hash="h", document_json="{}", written_by="y"
            )
        )
        is False
    )
    assert len(store.rows) == 1
    assert doc.revision == 1


def test_operator_writes_a_non_production_document_and_never_a_production_one() -> None:
    h, store = handler()
    assert write(h, document(), principal=OPERATOR).outcome is EnumPolicyOutcome.WRITTEN
    refused = write(
        h, document(environment="prod"), principal=OPERATOR, expected_revision=1
    )
    assert refused.outcome is EnumPolicyOutcome.REFUSED_PRODUCTION_TARGET
    assert len(store.rows) == 1


def test_unlisted_principal_is_refused() -> None:
    h, store = handler()
    assert (
        write(h, document(), principal="stranger").outcome
        is EnumPolicyOutcome.REFUSED_UNAUTHORIZED
    )
    assert store.rows == []


def _hash_ref(doc: ModelRecordSummaryPolicyDocument, **over: str) -> dict[str, str]:
    ref = {
        "behavior_hash": doc.behavior_hash(),
        "kind": "zz-kind-structured",
        "run_id": "run-1",
        "scope": "dev",
    }
    ref.update(over)
    return ref


def test_promotion_path_needs_a_matching_verdict_reference() -> None:
    h, store = handler()
    doc = document()
    assert (
        write(h, doc, principal=PROMOTION).outcome
        is EnumPolicyOutcome.REFUSED_VERDICT_REF
    )
    for bad in (
        _hash_ref(doc, behavior_hash="0" * 64),
        _hash_ref(doc, kind="zz-other"),
        _hash_ref(doc, scope="lab"),
        _hash_ref(doc, run_id=""),
    ):
        refused = write(h, doc, principal=PROMOTION, verdict_ref=bad)
        assert refused.outcome is EnumPolicyOutcome.REFUSED_VERDICT_REF, bad
    assert store.rows == []
    ok = write(h, doc, principal=PROMOTION, verdict_ref=_hash_ref(doc))
    assert ok.outcome is EnumPolicyOutcome.WRITTEN


def test_safety_principal_may_only_lower_a_stage() -> None:
    h, store = handler()
    write(h, document(stage="advisory"))
    # lowering advisory -> shadow and nothing else: accepted
    lowered = write(h, document(stage="shadow"), principal=SAFETY, expected_revision=1)
    assert lowered.outcome is EnumPolicyOutcome.WRITTEN
    # raising a stage: refused
    raised = write(h, document(stage="advisory"), principal=SAFETY, expected_revision=2)
    assert raised.outcome is EnumPolicyOutcome.REFUSED_UNAUTHORIZED
    # lowering plus changing a behavior field: refused
    changed = write(
        h, document(stage="off", short=301), principal=SAFETY, expected_revision=2
    )
    assert changed.outcome is EnumPolicyOutcome.REFUSED_UNAUTHORIZED
    # writing the same stage (nothing lowered): refused
    same = write(h, document(stage="shadow"), principal=SAFETY, expected_revision=2)
    assert same.outcome is EnumPolicyOutcome.REFUSED_UNAUTHORIZED
    assert len(store.rows) == 2


def test_stage_flip_changes_revision_but_not_behavior_hash_and_a_threshold_changes_it() -> (
    None
):
    assert (
        document(stage="shadow").behavior_hash()
        == document(stage="advisory").behavior_hash()
    )
    assert document(short=300).behavior_hash() != document(short=301).behavior_hash()
    assert (
        document(rung="zz-lab-a").behavior_hash()
        != document(rung="zz-lab-b").behavior_hash()
    )


def test_every_schema_field_is_classified_behavior_or_deployment() -> None:
    assert unclassified_fields(ModelRecordSummaryPolicyDocument) == []


# AC6 -------------------------------------------------------------------------
def test_writer_refuses_a_cloud_first_document_while_the_rubric_is_unmeasured() -> None:
    h, store = handler(verdict="unmeasured")
    refused = write(h, document(rung=CLOUD_BACKEND))
    assert refused.outcome is EnumPolicyOutcome.REFUSED_LAB_FIRST
    assert store.rows == []


def test_writer_accepts_cloud_first_only_when_the_rubric_is_fail() -> None:
    h, _ = handler(verdict="fail")
    assert write(h, document(rung=CLOUD_BACKEND)).outcome is EnumPolicyOutcome.WRITTEN
    h2, _ = handler(verdict="pass")
    assert (
        write(h2, document(rung=CLOUD_BACKEND)).outcome
        is EnumPolicyOutcome.REFUSED_LAB_FIRST
    )


def test_resolver_refuses_the_same_row_injected_past_the_writer_with_zero_calls() -> (
    None
):
    h, store = handler(verdict="unmeasured")
    doc = document(rung=CLOUD_BACKEND)
    store.rows.append(
        ModelStoredPolicyRow(
            revision=1,
            behavior_hash=doc.behavior_hash(),
            document_json=doc.model_dump_json(),
            written_by="direct-insert",
        )
    )
    client = FakeClient()
    result = _resolve(h, client=client)
    assert result.outcome is EnumPolicyOutcome.REFUSED_LAB_FIRST
    assert client.calls == []


# Schema validation -----------------------------------------------------------
def test_zero_or_two_effective_strategies_in_a_cell_are_refused() -> None:
    d = document_dict()
    d["kinds"][0]["bands"][0]["strategies"][1]["effective"] = True  # type: ignore[index]
    with pytest.raises(ValidationError):
        ModelRecordSummaryPolicyDocument.model_validate(d)
    d = document_dict()
    d["kinds"][0]["bands"][1]["strategies"][0]["effective"] = False  # type: ignore[index]
    with pytest.raises(ValidationError):
        ModelRecordSummaryPolicyDocument.model_validate(d)


def test_none_class_kind_accepts_no_model_strategy_and_no_rung() -> None:
    d = document_dict()
    d["kinds"][1]["bands"][0]["strategies"][0]["strategy"] = "whole"  # type: ignore[index]
    with pytest.raises(ValidationError):
        ModelRecordSummaryPolicyDocument.model_validate(d)
    d = document_dict()
    d["kinds"][1]["rungs"] = [{"backend_id": "zz-lab-x", "timeout_seconds": 5}]  # type: ignore[index]
    with pytest.raises(ValidationError):
        ModelRecordSummaryPolicyDocument.model_validate(d)


def test_unknown_class_and_duplicate_kind_are_refused() -> None:
    d = document_dict()
    d["kinds"][0]["summary_class"] = "summarization"  # type: ignore[index]
    with pytest.raises(ValidationError):
        ModelRecordSummaryPolicyDocument.model_validate(d)
    d = document_dict()
    d["kinds"].append(d["kinds"][0])  # type: ignore[attr-defined]
    with pytest.raises(ValidationError):
        ModelRecordSummaryPolicyDocument.model_validate(d)


def test_diff_kind_accepts_only_diffstat() -> None:
    d = document_dict()
    d["kinds"][1]["name"] = "diff"  # type: ignore[index]
    with pytest.raises(ValidationError):
        ModelRecordSummaryPolicyDocument.model_validate(d)  # mechanical is not diffstat
    for band in d["kinds"][1]["bands"]:  # type: ignore[index]
        band["strategies"][0]["strategy"] = "diffstat"
    ModelRecordSummaryPolicyDocument.model_validate(d)


def test_resolved_values_come_from_the_document_not_from_code() -> None:
    h, _ = handler()
    write(h, document(rung="zz-lab-random-7", short=777, long=9000))
    client = FakeClient()
    below = _resolve(h, length=776, client=client)
    assert below.outcome is EnumPolicyOutcome.SOURCE_ONLY
    at = _resolve(h, length=777, client=client)
    assert at.outcome is EnumPolicyOutcome.DISPATCHED
    assert client.calls == [("zz-lab-random-7", "a" * 64)]
    long = _resolve(h, length=9000, client=client)
    assert long.strategy == "cells_plus_lead"
    assert at.strategy == "whole"
