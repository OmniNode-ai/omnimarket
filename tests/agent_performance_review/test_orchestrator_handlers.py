# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
from datetime import UTC, datetime

import pytest

from omnimarket.models.agent_performance_review.enum_agent_performance_review_category import (
    EnumAgentPerformanceReviewCategory,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_error import (
    AgentPerformanceReviewError,
    EnumAgentPerformanceReviewErrorCode,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_form import (
    ModelAgentPerformanceReviewFormAddress,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_form_entry import (
    ModelAgentPerformanceReviewFormResult,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_requests import (
    ModelAgentPerformanceReviewFinishRequest,
    ModelAgentPerformanceReviewStartRequest,
)
from omnimarket.nodes.node_agent_performance_review_finish_orchestrator.runtime_agent_performance_review_finish import (
    build_handler as build_finish,
)
from omnimarket.nodes.node_agent_performance_review_start_orchestrator.runtime_agent_performance_review_start import (
    build_handler as build_start,
)
from tests.nodes.node_agent_performance_review_form_effect.local_store_fixture import (
    LocalSQLiteStore,
)

pytestmark = pytest.mark.unit


class Clock:
    def now(self):
        return datetime(2026, 1, 1, tzinfo=UTC)


class Deadline:
    def __init__(self):
        self.calls = 0

    def expires_at(self):
        self.calls += 1
        return 1e12


class Form:
    def __init__(self):
        self.requests = []
        self.fail = False

    def handle(self, request):
        self.requests.append(request)
        if self.fail:
            raise RuntimeError("private detail")
        return ModelAgentPerformanceReviewFormResult(
            status="running",
            address=ModelAgentPerformanceReviewFormAddress(
                base_url="http://127.0.0.1:1234", review_path_prefix="/reviews/"
            ),
        )


class Store:
    def __init__(self, inner):
        self.inner = inner
        self.requests = []
        self.results = []
        self.fail_token = False

    def handle(self, request):
        self.requests.append(request.body)
        if request.body.operation == "review_token" and self.fail_token:
            raise RuntimeError("private detail")
        result = self.inner.handle(request)
        self.results.append(result)
        return result

    def close(self):
        self.inner.close()


@pytest.fixture
def context(tmp_path):
    clock = Clock()
    store = Store(LocalSQLiteStore(tmp_path, clock=clock))
    form = Form()
    deadline = Deadline()
    return store, form, clock, deadline


def start_request(**kw):
    return ModelAgentPerformanceReviewStartRequest(
        request_id="one",
        title="Title",
        goal="Goal",
        success_criteria=("Done",),
        category=EnumAgentPerformanceReviewCategory.WRITING,
        **kw,
    )


def handler(builder, ctx):
    store, form, clock, deadline = ctx
    return builder(store=store, form_host=form, clock=clock, deadline=deadline)


def test_real_store_retries_and_shared_deadline(context):
    store, form, _, deadline = context
    start = handler(build_start, context)
    finish = handler(build_finish, context)
    one = start.handle(start_request())
    again = start.handle(start_request())
    assert one == again
    result = finish.handle(
        ModelAgentPerformanceReviewFinishRequest(
            task_id=one.task_id, event_id="finish", result="Done"
        )
    )
    retry = finish.handle(
        ModelAgentPerformanceReviewFinishRequest(
            task_id=one.task_id, event_id="finish", result="Done"
        )
    )
    assert result == retry
    assert result.review_url == one.review_url
    assert deadline.calls == 4
    assert all(r.deadline == 1e12 for r in store.requests + form.requests)
    assert all(r.operation == "start" for r in form.requests)


def test_form_failure_after_mutation_retry_preserves_task(context):
    store, form, _, _ = context
    start = handler(build_start, context)
    form.fail = True
    with pytest.raises(AgentPerformanceReviewError) as exc:
        start.handle(start_request())
    assert (
        exc.value.error.code
        == EnumAgentPerformanceReviewErrorCode.FORM_HOST_UNAVAILABLE
    )
    form.fail = False
    first = start.handle(start_request())
    assert first == start.handle(start_request())
    assert store.requests[0].operation == "start_task"


def test_token_failure_after_finish_retry_preserves_result(context):
    store, _, _, _ = context
    start = handler(build_start, context)
    finish = handler(build_finish, context)
    task = start.handle(start_request())
    req = ModelAgentPerformanceReviewFinishRequest(
        task_id=task.task_id, event_id="finish", result="Done"
    )
    store.fail_token = True
    with pytest.raises(AgentPerformanceReviewError) as exc:
        finish.handle(req)
    assert exc.value.error.code == EnumAgentPerformanceReviewErrorCode.STORE_UNAVAILABLE
    store.fail_token = False
    first = finish.handle(req)
    assert first == finish.handle(req)
    assert first.review_url == task.review_url


def test_late_baseline_is_preserved(context):
    start = handler(build_start, context)
    task = start.handle(start_request(baseline_missing=True))
    body = context[0].requests[0]
    assert body.request.baseline_missing is True
    assert context[0].results[0].body.task.baseline_missing is True
    assert task.task_id


def test_conflicting_start_preserves_typed_store_error(context):
    start = handler(build_start, context)
    start.handle(start_request())
    conflict = start_request().model_copy(update={"title": "Different"})
    with pytest.raises(AgentPerformanceReviewError) as exc:
        start.handle(conflict)
    assert exc.value.error.code == EnumAgentPerformanceReviewErrorCode.REQUEST_CONFLICT
    assert len(context[1].requests) == 1


def test_expired_deadline_preserves_timeout(context):
    class Expired:
        def expires_at(self):
            return 0.0

    store, form, clock, _ = context
    start = build_start(store=store, form_host=form, clock=clock, deadline=Expired())
    with pytest.raises(AgentPerformanceReviewError) as exc:
        start.handle(start_request())
    assert exc.value.error.code == EnumAgentPerformanceReviewErrorCode.TIMEOUT
    assert form.requests == []


@pytest.mark.parametrize("builder", [build_start, build_finish])
def test_constructor_and_builder_deadline_hints_resolve(builder):
    from typing import get_type_hints

    from omnimarket.protocols.protocol_call_deadline import ProtocolCallDeadline

    handler_type = get_type_hints(builder)["return"]
    assert get_type_hints(builder)["deadline"] is ProtocolCallDeadline
    assert get_type_hints(handler_type.__init__)["deadline"] is ProtocolCallDeadline


@pytest.mark.parametrize(
    ("failure", "code"),
    [
        (TimeoutError("detail"), EnumAgentPerformanceReviewErrorCode.TIMEOUT),
        (RuntimeError("detail"), EnumAgentPerformanceReviewErrorCode.STORE_UNAVAILABLE),
    ],
)
def test_deadline_provider_failure_is_typed_and_precedes_mutation(
    context, failure, code
):
    class Failed:
        def expires_at(self):
            raise failure

    store, form, clock, _ = context
    h = build_start(store=store, form_host=form, clock=clock, deadline=Failed())
    with pytest.raises(AgentPerformanceReviewError) as exc:
        h.handle(start_request())
    assert exc.value.error.code == code
    assert "detail" not in str(exc.value)
    assert store.requests == []
    assert form.requests == []


@pytest.mark.parametrize(
    "bad_result",
    [
        ModelAgentPerformanceReviewFormResult.model_construct(
            status="",
            address=ModelAgentPerformanceReviewFormAddress(
                base_url="http://127.0.0.1:1234", review_path_prefix="/reviews/"
            ),
        ),
        ModelAgentPerformanceReviewFormResult(status="running", address=None),
    ],
)
def test_missing_form_readiness_is_typed(context, bad_result):
    store, _, clock, deadline = context

    class FormWithoutReadiness:
        def handle(self, request):
            return bad_result

    h = build_start(
        store=store, form_host=FormWithoutReadiness(), clock=clock, deadline=deadline
    )
    with pytest.raises(AgentPerformanceReviewError) as exc:
        h.handle(start_request())
    assert (
        exc.value.error.code
        == EnumAgentPerformanceReviewErrorCode.FORM_HOST_UNAVAILABLE
    )
    assert [r.operation for r in store.requests] == ["start_task"]


@pytest.mark.parametrize("builder", [build_start, build_finish])
def test_typed_deadline_error_is_preserved(context, builder):
    from omnimarket.models.agent_performance_review.model_agent_performance_review_error import (
        ModelAgentPerformanceReviewError,
    )

    expected = AgentPerformanceReviewError(
        ModelAgentPerformanceReviewError(
            code=EnumAgentPerformanceReviewErrorCode.TIMEOUT
        )
    )

    class Failed:
        def expires_at(self):
            raise expected

    store, form, clock, _ = context
    h = builder(store=store, form_host=form, clock=clock, deadline=Failed())
    request = (
        start_request()
        if builder is build_start
        else ModelAgentPerformanceReviewFinishRequest(
            task_id="one", event_id="finish", result="Done"
        )
    )
    with pytest.raises(AgentPerformanceReviewError) as exc:
        h.handle(request)
    assert exc.value is expected
    assert store.requests == []
    assert form.requests == []
