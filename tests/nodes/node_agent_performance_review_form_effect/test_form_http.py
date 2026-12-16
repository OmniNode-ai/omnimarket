# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The local HTTP form and its native SQLite persistence across separate sessions."""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
import socket
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from threading import Thread
from unittest.mock import patch

import httpx
import pytest
import uvicorn
from fastapi import FastAPI
from pydantic import SecretStr

from omnimarket.models.agent_performance_review.model_agent_performance_review_error import (
    AgentPerformanceReviewError,
    EnumAgentPerformanceReviewErrorCode,
    ModelAgentPerformanceReviewError,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_form import (
    ModelAgentPerformanceReviewFormFacts,
    ModelAgentPerformanceReviewFormOverlay,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_records import (
    ModelAgentPerformanceReviewCard,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_review import (
    ModelAgentPerformanceReviewSkipRecord,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_run_details import (
    ModelAgentPerformanceReviewResource,
    ModelAgentPerformanceReviewRunDetails,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_store_entry import (
    ModelAgentPerformanceReviewStoreRequest,
)
from omnimarket.nodes.node_agent_performance_review_form_effect.form_host.address import (
    form_address,
)
from omnimarket.nodes.node_agent_performance_review_form_effect.form_http.app import (
    create_app,
)
from omnimarket.nodes.node_agent_performance_review_store_effect.handlers.sqlite_connection_adapter import (
    open_store,
)
from tests.agent_performance_review.fixtures import form_settings
from tests.nodes.node_agent_performance_review_form_effect.local_store_fixture import (
    LocalSQLiteStore,
    seed_review,
)

pytestmark = [pytest.mark.unit, pytest.mark.anyio]
NOW = datetime(2026, 5, 18, 12, tzinfo=UTC)
HOST = "127.0.0.1"
PORT = 49127
PREFIX = "/review/"
REPORT = {
    "request_id": "report",
    "title": "Review the draft",
    "goal": "Explain the totals",
    "result": "Totals explained",
}
RATINGS = {"run_overall": 5, "quality": 4, "speed": 3, "resource_efficiency": 2}


class FixedClock:
    def now(self) -> datetime:
        return NOW


def _app(store: LocalSQLiteStore, port: int, prefix: str = PREFIX) -> FastAPI:
    settings = ModelAgentPerformanceReviewFormOverlay(
        bind_host=HOST,
        port=port,
        startup_timeout_s=5,
        read_timeout_s=2,
        probe_timeout_s=2,
        max_body_bytes=1024,
    )
    facts = ModelAgentPerformanceReviewFormFacts(
        review_path_prefix=prefix, process_stamp_argv=("ps",)
    )
    return create_app(
        store=store,
        clock=store.clock,
        settings=settings,
        facts=facts,
        identity_key=b"synthetic-test-key-identity-only",
    )


@dataclass
class Form:
    store: LocalSQLiteStore
    client: httpx.AsyncClient
    token: SecretStr

    @property
    def page(self) -> str:
        return f"{PREFIX}{self.token.get_secret_value()}/"

    @property
    def origin(self) -> str:
        return f"http://{HOST}:{PORT}"

    async def get_card(self) -> ModelAgentPerformanceReviewCard:
        response = await self.client.get(self.page + "api/card")
        assert response.status_code == 200
        return ModelAgentPerformanceReviewCard.model_validate(response.json())

    async def submit(self, body: dict[str, object]) -> httpx.Response:
        return await self.client.post(
            self.page + "api/submit", json=body, headers={"Origin": self.origin}
        )

    def counts(self) -> tuple[int, int]:
        with open_store(self.store.overlay, NOW.isoformat()) as db:
            return (
                db.execute("SELECT COUNT(*) FROM task_reviews").fetchone()[0],
                db.execute(
                    "SELECT COUNT(*) FROM task_events WHERE kind='skip'"
                ).fetchone()[0],
            )


def _seed(
    store: LocalSQLiteStore,
    run_details: ModelAgentPerformanceReviewRunDetails | None = None,
) -> SecretStr:
    return seed_review(
        store,
        request_id=REPORT["request_id"],
        title=REPORT["title"],
        goal=REPORT["goal"],
        result=REPORT["result"],
        run_details=run_details,
    )


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
async def form(tmp_path: Path) -> AsyncIterator[Form]:
    store = LocalSQLiteStore(tmp_path / "review", clock=FixedClock())
    token = _seed(store)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_app(store, PORT), client=(HOST, 45000)),
        base_url=f"http://{HOST}:{PORT}",
        follow_redirects=False,
    ) as client:
        yield Form(store, client, token)
    store.close()


def _submission(revision: int) -> dict[str, object]:
    return {
        "revision": revision,
        "goal_met": "yes",
        "failure_reasons": [],
        "ratings": dict(RATINGS),
    }


def _assert_headers(response: httpx.Response, csp: str) -> None:
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["Referrer-Policy"] == "no-referrer"
    assert response.headers["Content-Security-Policy"] == csp


async def test_page_and_errors_share_the_exact_script_hash_and_headers(
    form: Form,
) -> None:
    page = await form.client.get(form.page)
    assert page.status_code == 200
    scripts = re.findall(
        r"<script>(.*?)</script>", page.text, re.DOTALL | re.IGNORECASE
    )
    assert len(scripts) == 1
    digest = base64.b64encode(hashlib.sha256(scripts[0].encode()).digest()).decode()
    csp = f"default-src 'none'; script-src 'sha256-{digest}'; style-src 'self'; connect-src 'self'; img-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    _assert_headers(page, csp)
    style = await form.client.get(form.page + "styles.css")
    assert style.status_code == 200
    assert "text/css" in style.headers["Content-Type"]
    _assert_headers(style, csp)
    for path in (
        "/app/",
        "/app/api/tasks",
        form.page.rstrip("/"),
        form.page + "index.html",
        f"{PREFIX}missing/api/card",
    ):
        error = await form.client.get(path)
        assert error.status_code == 404
        _assert_headers(error, csp)
    invalid = await form.submit({"skip": 1})
    assert invalid.status_code == 400
    _assert_headers(invalid, csp)


async def test_valid_submission_saves_review(form: Form) -> None:
    pending = await form.get_card()
    assert pending.status == "awaiting_review"
    assert pending.review is None
    assert pending.goal == REPORT["goal"]
    response = await form.submit(_submission(pending.revision))
    assert response.status_code == 200
    assert response.json()["status"] == "saved"
    saved = await form.get_card()
    assert saved.review is not None
    assert saved.review.ratings.model_dump() == RATINGS
    assert saved.review.recorded_at == NOW
    assert saved.status == "reviewed"
    assert form.counts() == (1, 0)


@pytest.mark.parametrize(
    ("host", "port", "prefix"),
    [
        (HOST, PORT, PREFIX),
        ("127.0.0.2", 62219, "/local/cards/"),
        ("127.0.0.1", 65535, "/"),
    ],
)
async def test_configured_review_link_routes_and_saves_at_its_own_origin(
    form: Form, host: str, port: int, prefix: str
) -> None:
    settings = ModelAgentPerformanceReviewFormOverlay.model_validate(
        {**form_settings(), "bind_host": host, "port": port}
    )
    facts = ModelAgentPerformanceReviewFormFacts(
        review_path_prefix=prefix, process_stamp_argv=("ps",)
    )
    address = form_address(settings, facts)
    assert address.base_url == f"http://{host}:{port}"
    url = address.review_url(form.token)
    assert url == f"{address.base_url}{prefix}{form.token.get_secret_value()}/"
    app = create_app(
        store=form.store,
        clock=form.store.clock,
        settings=settings,
        facts=facts,
        identity_key=b"synthetic-test-key-identity-only",
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app)) as client:
        assert (await client.get(url)).status_code == 200
        headers = {"Origin": address.base_url}
        skipped = await client.post(
            url + "api/submit", headers=headers, json={"skip": True}
        )
        assert skipped.json() == {"status": "skipped"}
        pending = ModelAgentPerformanceReviewCard.model_validate(
            (await client.get(url + "api/card")).json()
        )
        assert pending.review is None
        saved = await client.post(
            url + "api/submit", headers=headers, json=_submission(pending.revision)
        )
        assert saved.json() == {"status": "saved"}
        assert form.counts() == (1, 1)


def _record_post_review_rework(store: LocalSQLiteStore) -> None:
    with open_store(store.overlay, NOW.isoformat()) as db:
        task_id = db.execute(
            "SELECT task_id FROM task_records WHERE request_id=?",
            (REPORT["request_id"],),
        ).fetchone()[0]
    store.handle(
        ModelAgentPerformanceReviewStoreRequest.model_validate(
            {
                "body": {
                    "operation": "finish_task",
                    "now": NOW,
                    "request": {
                        "task_id": task_id,
                        "event_id": "later",
                        "result": "Revised after review",
                        "run_details": {"tools": ["later revision"]},
                    },
                }
            }
        )
    )


async def test_saved_card_is_read_only_and_uses_frozen_snapshot(form: Form) -> None:
    pending = await form.get_card()
    body = _submission(pending.revision)
    assert (await form.submit(body)).status_code == 200
    saved = await form.get_card()
    assert (await form.submit(body)).status_code == 200
    assert (
        await form.submit({**body, "ratings": {**RATINGS, "quality": 1}})
    ).status_code == 409
    _record_post_review_rework(form.store)
    assert (await form.get_card()) == saved
    assert saved.result == REPORT["result"]
    assert form.counts() == (1, 0)


async def test_skip_recorded_without_ratings(form: Form) -> None:
    pending = await form.get_card()
    response = await form.submit({"skip": True})
    assert response.status_code == 200
    assert response.json() == {"status": "skipped"}
    assert (await form.get_card()) == pending
    assert form.counts() == (0, 1)
    with open_store(form.store.overlay, NOW.isoformat()) as db:
        row = db.execute(
            "SELECT task_id, payload_json FROM task_events WHERE kind='skip'"
        ).fetchone()
    raw = json.loads(row["payload_json"])
    assert set(raw) == {"task_id", "recorded_at", "rubric_version"}
    assert ModelAgentPerformanceReviewSkipRecord.model_validate(
        raw
    ) == ModelAgentPerformanceReviewSkipRecord(
        task_id=row["task_id"], recorded_at=NOW, rubric_version="v1"
    )


@pytest.mark.parametrize(
    "origin", [None, "http://localhost:49127", "http://127.0.0.1:49128"]
)
async def test_foreign_origin_post_refused(form: Form, origin: str | None) -> None:
    response = await form.client.post(
        form.page + "api/submit",
        json={"skip": True},
        headers={} if origin is None else {"Origin": origin},
    )
    assert response.status_code == 403
    assert form.counts() == (0, 0)


async def test_wrong_host_refused(form: Form) -> None:
    response = await form.client.get(
        form.page + "api/card", headers={"Host": "localhost:49127"}
    )
    assert response.status_code == 403
    assert form.counts() == (0, 0)


async def test_post_access_guards_reject_foreign_host_and_origin(form: Form) -> None:
    for headers in (
        {"Host": "localhost:49127", "Origin": form.origin},
        {"Host": f"{HOST}:{PORT}", "Origin": "http://localhost:49127"},
    ):
        response = await form.client.post(
            form.page + "api/submit", json={"skip": True}, headers=headers
        )
        assert response.status_code == 403
    assert (
        await form.client.get(
            form.page + "api/card", headers={"Origin": "http://localhost:49127"}
        )
    ).status_code == 403
    assert form.counts() == (0, 0)


@pytest.mark.parametrize(
    ("body", "media", "status"),
    [
        pytest.param(b"{", "application/json", 400, id="malformed-json"),
        pytest.param(b'{"skip":1}', "application/json", 400, id="numeric-skip"),
        pytest.param(
            b'{"skip":true,"revision":2}',
            "application/json",
            400,
            id="skip-with-extra-field",
        ),
        pytest.param(
            b'{"revision":NaN}', "application/json", 400, id="nonfinite-number"
        ),
        pytest.param(b" " * 1025, "application/json", 413, id="over-body-limit"),
        pytest.param(b'{"skip":true}', "text/plain", 415, id="wrong-media-type"),
    ],
)
async def test_invalid_and_oversize_submission_rejected(
    form: Form, body: bytes, media: str, status: int
) -> None:
    response = await form.client.post(
        form.page + "api/submit",
        content=body,
        headers={"Origin": form.origin, "Content-Type": media},
    )
    assert response.status_code == status
    assert form.counts() == (0, 0)


async def test_missing_answers_invalid_ratings_and_stale_revision_record_nothing(
    form: Form,
) -> None:
    revision = (await form.get_card()).revision
    full = _submission(revision)
    missing_score = dict(RATINGS)
    del missing_score["speed"]
    for invalid in (
        {**full, "goal_met": "no"},
        {**full, "ratings": missing_score},
        {k: v for k, v in full.items() if k != "goal_met"},
        {k: v for k, v in full.items() if k != "revision"},
        {**full, "revision": True},
        {**full, "revision": str(revision)},
    ):
        assert (await form.submit(invalid)).status_code == 400
    assert (await form.submit({**full, "revision": revision - 1})).status_code == 409
    assert form.counts() == (0, 0)


async def test_health_and_logs_do_not_expose_token(
    form: Form, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="uvicorn.access")
    caplog.set_level(logging.INFO, logger="omnimarket")
    health = await form.client.get("/health")
    assert health.status_code == 200
    await form.get_card()
    assert form.token.get_secret_value() not in health.text
    assert form.token.get_secret_value() not in caplog.text


async def test_store_failure_is_recoverable_and_keeps_reply_private(form: Form) -> None:
    body = _submission((await form.get_card()).revision)
    failure = AgentPerformanceReviewError(
        ModelAgentPerformanceReviewError(
            code=EnumAgentPerformanceReviewErrorCode.STORE_UNAVAILABLE
        )
    )
    with patch.object(form.store, "handle", side_effect=failure):
        response = await form.submit(body)
    assert response.status_code == 500
    assert form.token.get_secret_value() not in response.text
    assert form.counts() == (0, 0)
    assert (await form.submit(body)).status_code == 200


async def test_failed_write_leaves_the_same_card_reviewable(
    form: Form, caplog: pytest.LogCaptureFixture
) -> None:
    pending = await form.get_card()
    answer = _submission(pending.revision)
    with patch(
        "omnimarket.nodes.node_agent_performance_review_store_effect.sqlite_store.dispatch.save_review",
        side_effect=RuntimeError(pending.goal),
    ) as failed_write:
        failure = await form.submit(answer)
    failed_write.assert_called_once()
    assert failure.status_code == 500
    assert failure.json() == {"error": "The review store is unavailable."}
    assert pending.goal not in caplog.text
    assert form.token.get_secret_value() not in caplog.text
    assert await form.get_card() == pending
    assert form.counts() == (0, 0)

    retry = await form.submit(answer)
    assert retry.status_code == 200
    assert retry.json() == {"status": "saved"}
    saved = await form.get_card()
    assert saved.review is not None
    assert saved.review.ratings.model_dump() == RATINGS
    assert form.counts() == (1, 0)


@contextmanager
def _serve(store: LocalSQLiteStore, port: int = 0) -> Iterator[httpx.Client]:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind((HOST, port))
        port = listener.getsockname()[1]
        config = uvicorn.Config(
            _app(store, port),
            host=HOST,
            port=port,
            access_log=False,
            log_config=None,
            log_level="warning",
            lifespan="off",
        )
        server = uvicorn.Server(config)
        worker = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        worker.start()
        try:
            deadline = time.monotonic() + 5
            while (
                not server.started and worker.is_alive() and time.monotonic() < deadline
            ):
                time.sleep(0.01)
            assert server.started
            with httpx.Client(
                base_url=f"http://{HOST}:{port}",
                trust_env=False,
                follow_redirects=False,
                timeout=3,
            ) as client:
                yield client
        finally:
            server.should_exit = True
            worker.join(timeout=5)
            assert not worker.is_alive()


@pytest.mark.parametrize(
    "run_details",
    [
        pytest.param(None, id="absent"),
        pytest.param(ModelAgentPerformanceReviewRunDetails(), id="empty"),
        pytest.param(
            ModelAgentPerformanceReviewRunDetails(tools=("local checker",)),
            id="partial",
        ),
        pytest.param(
            ModelAgentPerformanceReviewRunDetails(
                model="sample model",
                tools=("local checker", "SQLite"),
                resources=(
                    ModelAgentPerformanceReviewResource(
                        name="retries", value=0, unit="attempts"
                    ),
                    ModelAgentPerformanceReviewResource(
                        name="elapsed", value=1.25, unit="seconds"
                    ),
                ),
            ),
            id="complete",
        ),
    ],
)
def test_skip_then_same_link_saves_review(
    tmp_path: Path, run_details: ModelAgentPerformanceReviewRunDetails | None
) -> None:
    directory = tmp_path / "durable-store"
    first = LocalSQLiteStore(directory, clock=FixedClock())
    token = _seed(first, run_details)
    path = f"{PREFIX}{token.get_secret_value()}/"
    with _serve(first) as client:
        port = client.base_url.port
        assert port is not None
        link = str(client.base_url.join(path))
        origin = f"http://{HOST}:{port}"
        assert client.get(link).status_code == 200
        original = ModelAgentPerformanceReviewCard.model_validate(
            client.get(path + "api/card").json()
        )
        assert original.title == REPORT["title"]
        assert original.goal == REPORT["goal"]
        assert original.success_criteria == ("Check the result against the goal.",)
        assert original.result == REPORT["result"]
        assert original.run_details == run_details
        assert client.post(
            path + "api/submit", json={"skip": True}, headers={"Origin": origin}
        ).json() == {"status": "skipped"}
    first.close()

    reopened = LocalSQLiteStore(directory, clock=FixedClock())
    with _serve(reopened, port) as client:
        assert str(client.base_url.join(path)) == link
        pending = ModelAgentPerformanceReviewCard.model_validate(
            client.get(path + "api/card").json()
        )
        assert pending == original
        assert pending.review is None
        assert pending.status == "awaiting_review"
        assert (
            client.post(
                path + "api/submit",
                json=_submission(pending.revision),
                headers={"Origin": origin},
            ).json()["status"]
            == "saved"
        )
        frozen = ModelAgentPerformanceReviewCard.model_validate(
            client.get(path + "api/card").json()
        )
        assert frozen.review is not None
        assert frozen.review.ratings.model_dump() == RATINGS
        assert frozen.status == "reviewed"
        assert frozen.result == REPORT["result"]
        assert frozen.run_details == run_details
        _record_post_review_rework(reopened)
    reopened.close()

    after_rework = LocalSQLiteStore(directory, clock=FixedClock())
    with _serve(after_rework, port) as client:
        assert str(client.base_url.join(path)) == link
        displayed = ModelAgentPerformanceReviewCard.model_validate(
            client.get(path + "api/card").json()
        )
        assert displayed == frozen
    after_rework.close()
