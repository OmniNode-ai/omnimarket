# SPDX-FileCopyrightText: 2026 Andrey Zaynulin
# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Serve the local review form through its typed store boundary."""

from __future__ import annotations

import json
from typing import Never

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse, Response
from omnibase_spi.protocols.core.protocol_clock import ProtocolClock
from pydantic import SecretStr
from starlette.exceptions import HTTPException as StarletteHTTPException

from omnimarket.models.agent_performance_review.model_agent_performance_review_error import (
    AgentPerformanceReviewError,
    EnumAgentPerformanceReviewErrorCode,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_form import (
    ModelAgentPerformanceReviewFormFacts,
    ModelAgentPerformanceReviewFormOverlay,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_records import (
    ModelAgentPerformanceReviewCard,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_review import (
    ModelAgentPerformanceReviewSkip,
    ModelAgentPerformanceReviewSubmission,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_store_entry import (
    ModelAgentPerformanceReviewStoreCardRequest,
    ModelAgentPerformanceReviewStoreCardResult,
    ModelAgentPerformanceReviewStoreRequest,
    ModelAgentPerformanceReviewStoreResult,
    ModelAgentPerformanceReviewStoreSaveReviewRequest,
    ModelAgentPerformanceReviewStoreSaveReviewResult,
)
from omnimarket.nodes.node_agent_performance_review_form_effect.form_host.address import (
    form_address,
)
from omnimarket.nodes.node_agent_performance_review_form_effect.form_http.guards import (
    LocalReviewGuards,
)
from omnimarket.nodes.node_agent_performance_review_form_effect.form_http.identity import (
    identity_response,
)
from omnimarket.nodes.node_agent_performance_review_form_effect.form_http.page import (
    load_page,
)
from omnimarket.protocols.protocol_agent_performance_review_store import (
    ProtocolAgentPerformanceReviewStore,
)

_STORE_STATUS = {
    EnumAgentPerformanceReviewErrorCode.INVALID_REQUEST: 400,
    EnumAgentPerformanceReviewErrorCode.TASK_NOT_FOUND: 404,
    EnumAgentPerformanceReviewErrorCode.REQUEST_CONFLICT: 409,
    EnumAgentPerformanceReviewErrorCode.TASK_NOT_FINISHED: 409,
    EnumAgentPerformanceReviewErrorCode.REVIEW_EXISTS: 409,
    EnumAgentPerformanceReviewErrorCode.STALE_CARD: 409,
}
_MESSAGES = {
    400: "The review submission is invalid.",
    404: "The review page could not be found.",
    409: "This review has changed. Reopen the review before saving.",
    500: "The review store is unavailable.",
}


def _unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    fields: dict[str, object] = {}
    for key, value in pairs:
        if key in fields:
            raise ValueError("Duplicate JSON field.")
        fields[key] = value
    return fields


def _reject_constant(_value: str) -> Never:
    raise ValueError("Invalid JSON number.")


def _submission(
    body: bytes,
) -> ModelAgentPerformanceReviewSkip | ModelAgentPerformanceReviewSubmission:
    try:
        value = json.loads(
            body.decode("utf-8"),
            object_pairs_hook=_unique_fields,
            parse_constant=_reject_constant,
        )
        if isinstance(value, dict) and "skip" in value:
            return ModelAgentPerformanceReviewSkip.model_validate(value)
        return ModelAgentPerformanceReviewSubmission.model_validate(value)
    except (ValueError, RecursionError):
        raise HTTPException(400) from None


async def _http_error(_request: Request, error: Exception) -> Response:
    status = error.status_code if isinstance(error, StarletteHTTPException) else 500
    if status == 405:
        status = 404
    if status not in _MESSAGES:
        status = 500
    return JSONResponse({"error": _MESSAGES[status]}, status_code=status)


def create_app(
    *,
    store: ProtocolAgentPerformanceReviewStore,
    clock: ProtocolClock,
    settings: ModelAgentPerformanceReviewFormOverlay,
    facts: ModelAgentPerformanceReviewFormFacts,
    identity_key: bytes,
) -> FastAPI:
    html, css, csp = load_page()
    app = FastAPI(
        docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False
    )
    address = form_address(settings, facts)
    app.add_middleware(LocalReviewGuards, address=address, settings=settings, csp=csp)
    app.add_exception_handler(StarletteHTTPException, _http_error)
    review = address.review_path_prefix + "{token}/"

    def handle(
        request: ModelAgentPerformanceReviewStoreRequest,
    ) -> ModelAgentPerformanceReviewStoreResult:
        try:
            result = store.handle(request)
        except AgentPerformanceReviewError as error:
            raise HTTPException(_STORE_STATUS.get(error.error.code, 500)) from None
        except Exception:
            raise HTTPException(500) from None
        if not isinstance(result, ModelAgentPerformanceReviewStoreResult):
            raise HTTPException(500)
        return result

    def card_for(token: str) -> ModelAgentPerformanceReviewCard:
        result = handle(
            ModelAgentPerformanceReviewStoreRequest(
                body=ModelAgentPerformanceReviewStoreCardRequest(token=SecretStr(token))
            )
        )
        if not isinstance(result.body, ModelAgentPerformanceReviewStoreCardResult):
            raise HTTPException(500)
        if result.body.card is None:
            raise HTTPException(404)
        return result.body.card

    @app.get("/health")
    def health() -> Response:
        return JSONResponse({"status": "ok"})

    @app.get("/api/identity")
    def identity(request: Request) -> Response:
        return identity_response(request, identity_key)

    @app.get(review)
    def review_page(token: str) -> Response:
        card_for(token)
        return HTMLResponse(html)

    @app.get(review + "styles.css")
    def styles(token: str) -> Response:
        card_for(token)
        return Response(css, media_type="text/css")

    @app.get(review + "api/card")
    def card(token: str) -> Response:
        return JSONResponse(card_for(token).model_dump(mode="json"))

    def save(token: str, body: bytes) -> Response:
        card_for(token)
        submission = _submission(body)
        try:
            request = ModelAgentPerformanceReviewStoreSaveReviewRequest(
                token=SecretStr(token), submission=submission, now=clock.now()
            )
        except Exception:
            raise HTTPException(500) from None
        result = handle(ModelAgentPerformanceReviewStoreRequest(body=request))
        if not isinstance(
            result.body, ModelAgentPerformanceReviewStoreSaveReviewResult
        ):
            raise HTTPException(500)
        status = (
            "skipped"
            if isinstance(submission, ModelAgentPerformanceReviewSkip)
            else "saved"
        )
        return JSONResponse({"status": status})

    @app.post(review + "api/submit")
    async def submit(token: str, request: Request) -> Response:
        return await run_in_threadpool(save, token, await request.body())

    return app
