# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Acceptance of native, local, version-one task and review wire inputs."""

from importlib import import_module
from pathlib import Path
from pkgutil import iter_modules

import pytest
from pydantic import BaseModel, SecretStr, ValidationError

from omnimarket.models.agent_performance_review.model_agent_performance_review_form import (
    ModelAgentPerformanceReviewFormAddress as FormAddress,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_form import (
    ModelAgentPerformanceReviewFormFacts as FormFacts,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_form import (
    ModelAgentPerformanceReviewFormOverlay as FormOverlay,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_form import (
    ModelAgentPerformanceReviewStoreOverlay as StoreOverlay,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_records import (
    ModelAgentPerformanceReviewCard as Card,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_records import (
    ModelAgentPerformanceReviewExportLine as ExportLine,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_records import (
    ModelAgentPerformanceReviewTask as Task,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_requests import (
    ModelAgentPerformanceReviewFinishRequest as FinishRequest,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_requests import (
    ModelAgentPerformanceReviewStartRequest as StartRequest,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_review import (
    ModelAgentPerformanceReviewHumanReviewV1 as HumanReviewV1,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_review import (
    ModelAgentPerformanceReviewRatings as Ratings,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_review import (
    ModelAgentPerformanceReviewSkip as Skip,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_review import (
    ModelAgentPerformanceReviewSkipRecord as SkipRecord,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_review import (
    ModelAgentPerformanceReviewSubmission as Submission,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_run_details import (
    ModelAgentPerformanceReviewResource as Resource,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_run_details import (
    ModelAgentPerformanceReviewRunDetails as RunDetails,
)
from tests.agent_performance_review.fixtures import (
    finish_body,
    form_settings,
    rating_rows,
    start_body,
    submission_body,
)

pytestmark = pytest.mark.unit


def test_valid_human_submission_preserves_all_four_ratings() -> None:
    saved = Submission.model_validate(submission_body())
    assert saved.model_dump(mode="json") == submission_body()
    negative = {
        **submission_body(),
        "goal_met": "no",
        "failure_reasons": ["incomplete", "missed_brief", "incorrect", "missing_tool"],
    }
    assert Submission.model_validate(negative).model_dump(mode="json") == negative


@pytest.mark.parametrize("field", tuple(rating_rows()))
@pytest.mark.parametrize("score", [0, 6, 2.5, "4"])
def test_invalid_score_is_refused_for_each_row(field: str, score: object) -> None:
    with pytest.raises(ValidationError):
        Ratings.model_validate({**rating_rows(), field: score})


@pytest.mark.parametrize("field", tuple(rating_rows()))
def test_ratings_reject_boolean(field: str) -> None:
    with pytest.raises(ValidationError):
        Ratings.model_validate({**rating_rows(), field: True})


@pytest.mark.parametrize("field", tuple(rating_rows()))
def test_each_rating_is_required(field: str) -> None:
    rows = rating_rows()
    del rows[field]
    with pytest.raises(ValidationError):
        Submission.model_validate({**submission_body(), "ratings": rows})


def test_yes_rejects_failure_reasons() -> None:
    with pytest.raises(ValidationError):
        Submission.model_validate(
            {**submission_body(), "failure_reasons": ["incorrect"]}
        )


@pytest.mark.parametrize("reasons", [[], ["other"], ["incorrect", "incorrect"]])
def test_no_verdict_requires_known_distinct_reasons(reasons: list[str]) -> None:
    with pytest.raises(ValidationError):
        Submission.model_validate(
            {**submission_body(), "goal_met": "no", "failure_reasons": reasons}
        )


@pytest.mark.parametrize("verdict", [None, True, "maybe"])
def test_goal_met_requires_known_verdict(verdict: object) -> None:
    with pytest.raises(ValidationError):
        Submission.model_validate({**submission_body(), "goal_met": verdict})


@pytest.mark.parametrize("revision", [0, -1, 1.0])
def test_submission_revision_requires_positive_strict_int(revision: object) -> None:
    with pytest.raises(ValidationError):
        Submission.model_validate({**submission_body(), "revision": revision})


@pytest.mark.parametrize("revision", [True, False, None, "1", "invalid"])
def test_revision_rejects_bool_and_malformed_values(revision: object) -> None:
    with pytest.raises(ValidationError):
        Submission.model_validate({**submission_body(), "revision": revision})


def test_submission_requires_explicit_revision() -> None:
    body = submission_body()
    del body["revision"]
    with pytest.raises(ValidationError):
        Submission.model_validate(body)


def test_submission_accepts_valid_strict_revision() -> None:
    assert Submission.model_validate({**submission_body(), "revision": 2}).revision == 2


def test_skip_accepts_exact_true() -> None:
    assert Skip.model_validate_json('{"skip":true}').model_dump() == {"skip": True}
    for body in ("{}", '{"skip":false}', '{"skip":"true"}'):
        with pytest.raises(ValidationError):
            Skip.model_validate_json(body)


@pytest.mark.parametrize("body", ['{"skip":1}', '{"skip":1.0}'])
def test_skip_rejects_numeric_true(body: str) -> None:
    with pytest.raises(ValidationError):
        Skip.model_validate_json(body)


@pytest.mark.parametrize("field", ["ratings", "revision", "goal_met"])
def test_skip_rejects_extra_fields(field: str) -> None:
    with pytest.raises(ValidationError):
        Skip.model_validate({"skip": True, field: submission_body()[field]})


def test_stored_human_review_forbids_submission_revision() -> None:
    review = {
        **submission_body(),
        "rubric_version": "v1",
        "recorded_at": "2026-01-01T12:00:00Z",
    }
    with pytest.raises(ValidationError):
        HumanReviewV1.model_validate(review)
    del review["revision"]
    assert HumanReviewV1.model_validate(review).recorded_at.utcoffset() is not None
    with pytest.raises(ValidationError):
        HumanReviewV1.model_validate({**review, "rubric_version": "v0"})
    with pytest.raises(ValidationError):
        HumanReviewV1.model_validate({**review, "recorded_at": "2026-01-01T12:00:00"})


def test_start_model_validates_baseline_source() -> None:
    started = StartRequest.model_validate(start_body())
    assert started.baseline_source == "agent-reported"
    assert started.baseline_missing is False
    selected = StartRequest.model_validate(
        {**start_body(), "baseline_source": "user-stated"}
    )
    assert selected.baseline_source == "user-stated"
    with pytest.raises(ValidationError):
        StartRequest.model_validate({**start_body(), "baseline_source": "unknown"})


def test_finish_accepts_reported_model_name() -> None:
    details = {
        "source": "agent-reported",
        "model": "report-writer",
        "tools": ["editor"],
        "resources": [{"name": "pages", "value": 1.5, "unit": "pages"}],
    }
    finished = FinishRequest.model_validate({**finish_body(), "run_details": details})
    assert finished.model_dump(mode="json")["run_details"] == details
    assert FinishRequest.model_validate(finish_body()).run_details is None
    with pytest.raises(ValidationError):
        FinishRequest.model_validate(
            {**finish_body(), "run_details": {**details, "source": "runtime-observed"}}
        )


def test_run_details_model_requires_text() -> None:
    with pytest.raises(ValidationError):
        RunDetails.model_validate({"source": "agent-reported", "model": 4})


@pytest.mark.parametrize(
    ("field", "value"),
    [
        pytest.param("title", "x" * 4001, id="title-too-long"),
        pytest.param("goal", "x" * 4001, id="goal-too-long"),
        ("title", "  "),
        ("goal", "\n"),
        ("runtime", "x" * 513),
        ("success_criteria", []),
        ("success_criteria", ["x"] * 201),
        ("success_criteria", ["x" * 4001]),
        ("success_criteria", [" "]),
        ("request_id", "x" * 129),
        ("request_id", "bad/id"),
        ("category", "arbitrary"),
    ],
)
def test_start_rejects_out_of_bounds(field: str, value: object) -> None:
    with pytest.raises(ValidationError):
        StartRequest.model_validate({**start_body(), field: value})


def test_text_at_limit_is_preserved_and_trimmed() -> None:
    assert (
        StartRequest.model_validate(
            {**start_body(), "title": " " + "a" * 4000 + " "}
        ).title
        == "a" * 4000
    )
    assert (
        FinishRequest.model_validate({**finish_body(), "result": "a" * 4000}).result
        == "a" * 4000
    )


def test_success_criterion_length_is_bounded_before_trimming() -> None:
    card = {
        "status": "awaiting_review",
        "revision": 1,
        "title": "Review draft",
        "goal": "Check completeness",
    }
    for model, fields in ((StartRequest, start_body()), (Card, card)):
        criterion = "a" * 3999
        valid = model.model_validate({**fields, "success_criteria": [" " + criterion]})
        assert valid.success_criteria == (criterion,)
        with pytest.raises(ValidationError):
            model.model_validate(
                {**fields, "success_criteria": [" " + criterion + " "]}
            )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        pytest.param("result", "x" * 4001, id="result-too-long"),
        ("result", ""),
        ("result", {"note": "done"}),
        ("event_id", "x" * 129),
        ("event_id", "bad/id"),
    ],
)
def test_finish_rejects_out_of_bounds(field: str, value: object) -> None:
    with pytest.raises(ValidationError):
        FinishRequest.model_validate({**finish_body(), field: value})


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("model", "x" * 201),
        ("model", ""),
        ("tools", ["x" * 121]),
        ("tools", [""]),
        ("tools", [f"tool-{i}" for i in range(65)]),
        ("tools", ["editor", "editor"]),
        (
            "resources",
            [{"name": f"r{i}", "value": 1, "unit": "items"} for i in range(17)],
        ),
        ("resources", [{"name": "page", "value": i, "unit": "items"} for i in (1, 2)]),
    ],
)
def test_run_detail_bounds_and_uniqueness(field: str, value: object) -> None:
    with pytest.raises(ValidationError):
        RunDetails.model_validate({"source": "agent-reported", field: value})


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("name", "x" * 65),
        ("name", "2pages"),
        ("unit", "x" * 33),
        ("unit", ""),
        ("value", -1),
        ("value", True),
        ("value", "2"),
    ],
)
def test_resource_bounds(field: str, value: object) -> None:
    with pytest.raises(ValidationError):
        Resource.model_validate(
            {"name": "pages", "value": 1, "unit": "pages", field: value}
        )


@pytest.mark.parametrize("number", [float("nan"), float("inf"), -float("inf")])
def test_resource_value_must_be_finite(number: float) -> None:
    with pytest.raises(ValidationError):
        Resource.model_validate({"name": "pages", "value": number, "unit": "pages"})


def test_resource_rejects_json_nan() -> None:
    with pytest.raises(ValidationError):
        Resource.model_validate_json('{"name":"pages","value":NaN,"unit":"pages"}')


def test_resource_rejects_json_infinity() -> None:
    with pytest.raises(ValidationError):
        Resource.model_validate_json('{"name":"pages","value":Infinity,"unit":"pages"}')


@pytest.mark.parametrize(
    "sample",
    [
        "sb_" + "secret_" + "a" * 20,
        "prefix:sb_" + "secret_" + "b" * 12,
        "Be" + "arer" + " short",
        "prefix:github_" + "pat_" + "c" * 12,
        "prefix:s" + "k-" + "d" * 16,
        "xo" + "xb-" + "e" * 12,
        "ey" + "J" + "f" * 20 + "." + "g" * 10 + "." + "h" * 10,
        "-----BEGIN " + "PRIVATE KEY-----",
        "gh" + "p_" + "f" * 16,
    ],
    ids=[
        "service-secret",
        "embedded-service-secret",
        "bearer",
        "personal-access",
        "model-api",
        "chat-bot",
        "signed-token",
        "private-key",
        "repository-token",
    ],
)
def test_agent_text_refuses_synthetic_secret_samples(sample: str) -> None:
    with pytest.raises(ValidationError):
        StartRequest.model_validate(
            {**start_body(), "goal": f"Check {sample} in this draft"}
        )
    with pytest.raises(ValidationError):
        FinishRequest.model_validate(
            {**finish_body(), "result": f"Found {sample} in the draft"}
        )


@pytest.mark.parametrize(
    "name", ["api_key", "private_key", "service_access_token", "authorization"]
)
def test_resource_rejects_credential_shaped_names(name: str) -> None:
    with pytest.raises(ValidationError):
        Resource.model_validate({"name": name, "value": 1, "unit": "items"})


@pytest.mark.parametrize("host", ["192.0.2.10", "localhost", "::1", "0.0.0.0"])
def test_overlay_rejects_non_loopback_and_invalid_bind_addresses(host: str) -> None:
    with pytest.raises(ValidationError):
        FormOverlay.model_validate({**form_settings(), "bind_host": host})


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("port", 0),
        ("port", 65536),
        ("port", True),
        ("port", "9000"),
        ("startup_timeout_s", 0),
        ("startup_timeout_s", 121),
        ("read_timeout_s", 0),
        ("read_timeout_s", 61),
        ("probe_timeout_s", 0),
        ("probe_timeout_s", 31),
        ("max_body_bytes", 1023),
        ("max_body_bytes", 65537),
        ("max_body_bytes", True),
        ("max_body_bytes", "8192"),
        ("unknown", 1),
    ],
)
def test_form_overlay_field_bounds(field: str, value: object) -> None:
    with pytest.raises(ValidationError):
        FormOverlay.model_validate({**form_settings(), field: value})


def test_overlay_sections_accept_valid_settings(tmp_path: Path) -> None:
    assert str(FormOverlay.model_validate(form_settings()).bind_host) == "127.0.0.1"
    assert (
        Path(
            StoreOverlay.model_validate(
                {"data_dir": str(tmp_path), "sqlite_busy_timeout_ms": 1000}
            ).data_dir
        )
        == tmp_path
    )


@pytest.mark.parametrize("timeout", [0, 10_001, True, "1000"])
def test_store_overlay_requires_bounded_integer_timeout(
    tmp_path: Path, timeout: object
) -> None:
    with pytest.raises(ValidationError):
        StoreOverlay.model_validate(
            {"data_dir": str(tmp_path), "sqlite_busy_timeout_ms": timeout}
        )


def test_store_overlay_requires_absolute_path() -> None:
    with pytest.raises(ValidationError):
        StoreOverlay.model_validate(
            {"data_dir": "relative", "sqlite_busy_timeout_ms": 10}
        )


@pytest.mark.parametrize(
    "origin",
    [
        "http://192.0.2.10:8000",
        "http://localhost:8000",
        "http://[::1]:8000",
        "https://127.0.0.1:8000",
        "http://127.0.0.1:8000/other",
        "http://127.0.0.1:8000/?q=1",
    ],
)
def test_form_address_requires_numeric_loopback_http_origin(origin: str) -> None:
    with pytest.raises(ValidationError):
        FormAddress.model_validate(
            {"base_url": origin, "review_path_prefix": "/review/"}
        )


@pytest.mark.parametrize("prefix", ["/review/", "/local/review/"])
def test_review_url_uses_contract_prefix_and_token(prefix: str) -> None:
    address = FormAddress.model_validate(
        {"base_url": "http://127.0.0.1:8080", "review_path_prefix": prefix}
    )
    assert (
        address.review_url(SecretStr("example-card"))
        == f"http://127.0.0.1:8080{prefix}example-card/"
    )


@pytest.mark.parametrize("prefix", ["local/", "/review", "/Review/", "/card?/"])
def test_form_address_requires_path_prefix(prefix: str) -> None:
    with pytest.raises(ValidationError):
        FormAddress.model_validate(
            {"base_url": "http://127.0.0.1:8000", "review_path_prefix": prefix}
        )


def test_requests_forbid_unknown_fields() -> None:
    for model, body in [
        (StartRequest, start_body()),
        (FinishRequest, finish_body()),
        (Submission, submission_body()),
    ]:
        with pytest.raises(ValidationError) as error:
            model.model_validate({**body, "unexpected_field": 1})
        assert any(
            e["loc"] == ("unexpected_field",) and e["type"] == "extra_forbidden"
            for e in error.value.errors()
        )


def test_all_shared_wire_models_are_frozen_and_forbid_unknown_fields() -> None:
    import omnimarket.models.agent_performance_review as shared

    classes: set[type[BaseModel]] = set()
    for member in iter_modules(shared.__path__):
        module = import_module(f"{shared.__name__}.{member.name}")
        classes.update(
            value
            for value in vars(module).values()
            if isinstance(value, type)
            and issubclass(value, BaseModel)
            and value.__module__ == module.__name__
        )
    assert Ratings in classes
    for model in sorted(classes, key=lambda cls: cls.__name__):
        assert model.model_config.get("frozen") is True, model.__name__
        with pytest.raises(ValidationError) as error:
            model.model_validate({"unexpected_field": 1})
        assert any(
            e["loc"] == ("unexpected_field",) and e["type"] == "extra_forbidden"
            for e in error.value.errors()
        ), model.__name__
        assert not any("anchor" in name for name in model.model_fields), model.__name__


def test_skip_record_keeps_task_time_and_question_version_only() -> None:
    body = {
        "task_id": "task-1",
        "recorded_at": "2026-01-01T12:00:00Z",
        "rubric_version": "v1",
    }
    stored = SkipRecord.model_validate(body)
    assert set(stored.model_dump(mode="json")) == set(body)
    assert stored.task_id == body["task_id"]
    assert stored.rubric_version == body["rubric_version"]
    assert stored.recorded_at.isoformat() == "2026-01-01T12:00:00+00:00"
    for invalid in (
        {**body, "ratings": rating_rows()},
        {**body, "recorded_at": "2026-01-01T12:00:00"},
        {**body, "rubric_version": "v0"},
    ):
        with pytest.raises(ValidationError):
            SkipRecord.model_validate(invalid)


def test_form_facts_match_contract_shape() -> None:
    facts = {
        "review_path_prefix": "/local/card/",
        "process_stamp_argv": ["stat-tool", "{pid}"],
    }
    assert set(FormFacts.model_fields) == set(facts)
    assert FormFacts.model_validate(facts).model_dump(mode="json") == facts
    for patch in (
        {"process_stamp_argv": []},
        {"process_stamp_argv": "stat-tool"},
        {"review_path_prefix": "broken"},
        {"port": 8080},
    ):
        with pytest.raises(ValidationError):
            FormFacts.model_validate({**facts, **patch})


def test_export_keeps_skips_distinct_from_review() -> None:
    recorded_at = "2026-04-10T09:00:00Z"
    snapshot = {
        **start_body(),
        "task_id": "task-1",
        "created_at": recorded_at,
        "updated_at": recorded_at,
        "status": "awaiting_review",
        "result": "Edited the report",
        "revision": 1,
    }
    skipped = ExportLine.model_validate({**snapshot, "skip_count": 2})
    assert skipped.review is None
    assert skipped.skip_count == 2
    assert skipped.rubric_version == "v1"
    review = {
        name: value for name, value in submission_body().items() if name != "revision"
    }
    review.update(recorded_at=recorded_at, rubric_version="v1")
    reviewed = {**snapshot, "status": "reviewed", "review": review, "skip_count": 2}
    exported = ExportLine.model_validate(reviewed).model_dump(mode="json")
    assert exported["review"]["ratings"] == rating_rows()
    assert exported["skip_count"] == 2
    assert "token" not in exported
    assert "review_token" not in exported
    with pytest.raises(ValidationError):
        ExportLine.model_validate({**snapshot, "skip_count": 0})
    for invalid in (-1, True, "2"):
        with pytest.raises(ValidationError):
            ExportLine.model_validate({**snapshot, "skip_count": invalid})


def test_task_and_card_require_reviews_for_reviewed_status() -> None:
    summary = {
        "title": "Edit report",
        "goal": "Use plain language",
        "success_criteria": ["Clear summary"],
        "result": "Revised",
        "status": "reviewed",
        "revision": 2,
    }
    task = {
        **start_body(),
        **summary,
        "task_id": "task-1",
        "created_at": "2026-04-10T09:00:00Z",
        "updated_at": "2026-04-10T09:03:00Z",
    }
    for model, fields in ((Card, summary), (Task, task)):
        with pytest.raises(ValidationError):
            model.model_validate(fields)
        readable = model.model_validate(
            {**fields, "status": "awaiting_review"}
        ).model_dump(mode="json")
        assert readable["review"] is None
        assert "review_token" not in readable
        assert "token" not in readable


def test_store_entry_requires_typed_per_operation_body() -> None:
    from omnimarket.models.agent_performance_review.model_agent_performance_review_store_entry import (
        ModelAgentPerformanceReviewStoreRequest as StoreRequest,
    )
    from omnimarket.models.agent_performance_review.model_agent_performance_review_store_entry import (
        ModelAgentPerformanceReviewStoreResult as StoreResult,
    )

    assert set(StoreRequest.model_fields) == {"body"}
    assert set(StoreResult.model_fields) == {"body"}
    opened = StoreRequest.model_validate(
        {"body": {"operation": "open", "deadline": 10.5}}
    )
    assert opened.body.deadline == 10.5
    assert (
        StoreResult.model_validate(
            {"body": {"operation": "open", "schema_version": 1}}
        ).body.schema_version
        == 1
    )
    for unknown in ("import_alpha", "other"):
        with pytest.raises(ValidationError):
            StoreRequest.model_validate({"body": {"operation": unknown}})
    with pytest.raises(ValidationError):
        StoreRequest.model_validate({"operation": "open"})
    with pytest.raises(ValidationError):
        StoreRequest.model_validate({"body": {"operation": "open", "result": "extra"}})


def test_store_accepts_review_and_skip_as_distinct_bodies() -> None:
    from omnimarket.models.agent_performance_review.model_agent_performance_review_store_entry import (
        ModelAgentPerformanceReviewStoreRequest as StoreRequest,
    )

    base = {
        "operation": "save_review",
        "token": "example-card",
        "now": "2026-04-10T09:00:00Z",
    }
    for submission, expected in (
        ({"skip": True}, Skip),
        (submission_body(), Submission),
    ):
        request = StoreRequest.model_validate(
            {"body": {**base, "submission": submission}}
        )
        assert isinstance(request.body.submission, expected)
        assert isinstance(request.body.token, SecretStr)
        assert request.body.deadline is None
    with pytest.raises(ValidationError):
        StoreRequest.model_validate(
            {"body": {**base, "submission": {"skip": True, "ratings": rating_rows()}}}
        )


def test_store_token_result_is_private_and_unknown_card_is_empty() -> None:
    from omnimarket.models.agent_performance_review.model_agent_performance_review_store_entry import (
        ModelAgentPerformanceReviewStoreResult as StoreResult,
    )

    token = StoreResult.model_validate(
        {"body": {"operation": "review_token", "token": "example-card"}}
    )
    assert isinstance(token.body.token, SecretStr)
    assert "example-card" not in token.model_dump_json()
    empty = StoreResult.model_validate({"body": {"operation": "card", "card": None}})
    assert empty.body.card is None


def test_form_entry_carries_deadline_and_rejects_unwired_operations() -> None:
    from omnimarket.models.agent_performance_review.model_agent_performance_review_form_entry import (
        ModelAgentPerformanceReviewFormRequest as FormRequest,
    )

    serving = FormRequest.model_validate({"operation": "serve", "deadline": 100.25})
    assert serving.deadline == 100.25
    assert FormRequest.model_validate({"operation": "serve"}).deadline is None
    starting = FormRequest.model_validate({"operation": "start", "deadline": 100.25})
    assert starting.model_dump(mode="json") == {
        "operation": "start",
        "deadline": 100.25,
    }
    assert serving.model_dump(mode="json") == {"operation": "serve", "deadline": 100.25}
    for unknown in ("init", "status", "stop", "import_alpha", "export"):
        with pytest.raises(ValidationError):
            FormRequest.model_validate({"operation": unknown})


def test_protocols_declare_exact_runtime_model_types() -> None:
    from typing import get_type_hints

    from omnimarket.models.agent_performance_review.model_agent_performance_review_form_entry import (
        ModelAgentPerformanceReviewFormRequest,
        ModelAgentPerformanceReviewFormResult,
    )
    from omnimarket.models.agent_performance_review.model_agent_performance_review_store_entry import (
        ModelAgentPerformanceReviewStoreRequest,
        ModelAgentPerformanceReviewStoreResult,
    )
    from omnimarket.protocols.protocol_agent_performance_review_form_host import (
        ProtocolAgentPerformanceReviewFormHost,
    )
    from omnimarket.protocols.protocol_agent_performance_review_store import (
        ProtocolAgentPerformanceReviewStore,
    )

    for protocol, request, result in (
        (
            ProtocolAgentPerformanceReviewFormHost,
            ModelAgentPerformanceReviewFormRequest,
            ModelAgentPerformanceReviewFormResult,
        ),
        (
            ProtocolAgentPerformanceReviewStore,
            ModelAgentPerformanceReviewStoreRequest,
            ModelAgentPerformanceReviewStoreResult,
        ),
    ):
        assert get_type_hints(protocol.handle) == {"request": request, "return": result}
    assert get_type_hints(ProtocolAgentPerformanceReviewStore.close) == {
        "return": type(None)
    }


def test_store_export_accepts_typed_cursor_and_page_bounds() -> None:
    import omnimarket.models.agent_performance_review.model_agent_performance_review_store_entry as entry

    for limit in (1, 1000):
        request = entry.ModelAgentPerformanceReviewStoreRequest.model_validate(
            {"body": {"operation": "export", "after_task_id": "task_a", "limit": limit}}
        )
        assert isinstance(
            request.body, entry.ModelAgentPerformanceReviewStoreExportRequest
        )
        assert request.body.after_task_id == "task_a"
        assert request.body.limit == limit
    for invalid in (
        {},
        {"limit": 0},
        {"limit": 1001},
        {"limit": True},
        {"limit": "20"},
        {"limit": 2, "after_task_id": ""},
    ):
        with pytest.raises(ValidationError):
            entry.ModelAgentPerformanceReviewStoreRequest.model_validate(
                {"body": {"operation": "export", **invalid}}
            )
    result = entry.ModelAgentPerformanceReviewStoreResult.model_validate(
        {"body": {"operation": "export", "lines": [], "next_after_task_id": None}}
    )
    assert isinstance(result.body, entry.ModelAgentPerformanceReviewStoreExportResult)
    assert result.body.lines == ()
