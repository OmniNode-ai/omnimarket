# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The red-facts record is built from the whole log, not its tail (OMN-23832).

A job with a service container ends its log with that container's output, so a record built from
the last window of the log held only the Postgres lines and none of the failing pytest step. The
filler pages the cached log (cache-only, no GitHub read) and the digest keeps the failing step's
lines alone.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from omnimarket.nodes.node_job_log_filler_effect.handlers.adapter_job_log_readers import (
    InMemoryJobLogReader,
)
from omnimarket.nodes.node_job_log_filler_effect.handlers.adapter_red_facts import (
    RedFactsStore,
    build_record,
)
from omnimarket.nodes.node_job_log_filler_effect.handlers.handler_job_log_filler import (
    HandlerJobLogFiller,
)
from omnimarket.nodes.node_job_log_filler_effect.models.model_job_log_filler import (
    ModelJobLogFillRequest,
)
from tests.nodes.node_job_log_filler_effect.planted import (
    HEAD,
    RED_JOB,
    REPO,
    SUMMARY_JOB,
    overlay,
    transport_for,
    watcher_state,
)

pytestmark = pytest.mark.unit

FAILING_TEST = "FAILED tests/nodes/x.py::test_y - AssertionError: no"


def service_container_log(container_lines: int = 3000) -> str:
    """A pytest step that fails early, then a Postgres service container's output to the end."""
    container = "".join(
        f"2026-11-11T16:01:{i % 60:02d}.0Z 2026-11-11 16:01:00 UTC [{i}] ERROR  "
        f'relation "t{i}" does not exist\n'
        for i in range(container_lines)
    )
    return (
        "2026-11-11T16:00:00.0Z ##[group]Run uv run pytest tests/nodes/x.py\n"
        "2026-11-11T16:00:01.0Z collecting\n"
        f"2026-11-11T16:00:03.0Z {FAILING_TEST}\n"
        "2026-11-11T16:00:04.0Z ##[endgroup]\n"
        "2026-11-11T16:00:05.0Z ##[error]Process completed with exit code 1.\n"
        "2026-11-11T16:00:06.0Z ##[group]Stop containers\n"
        f"{container}"
    )


def test_a_record_of_a_service_container_job_holds_the_failing_test_line() -> None:
    text = service_container_log()
    record = build_record(
        repo=REPO,
        pr_number=1,
        head_sha=HEAD,
        job_name="Tests Gate",
        job_id=RED_JOB,
        text=text,
        total_bytes=len(text),
        cache_path=None,
        overlay=overlay(),
        now=datetime(2026, 11, 11, tzinfo=UTC),
    )
    assert record.failing_step == "Run uv run pytest tests/nodes/x.py"
    assert any(FAILING_TEST in line for line in record.digest_lines)
    assert not any("does not exist" in line for line in record.digest_lines)


def test_the_filler_pages_the_cached_log_so_the_record_holds_the_failing_test(
    tmp_path: Path,
) -> None:
    body = service_container_log().encode()
    assert len(body) > 65536  # the last window holds container output only
    transport = transport_for(RED_JOB, SUMMARY_JOB, bodies={RED_JOB: (200, body)})
    store = RedFactsStore(tmp_path / "state" / "red-facts")
    handler = HandlerJobLogFiller(
        overlay=overlay(),
        reader_factory=lambda _profile: InMemoryJobLogReader(
            tmp_path / "job-logs",
            ttl_seconds=86400,
            tail_bytes=4096,
            transport_factory=lambda: transport,
        ),
        state_reader=watcher_state,
        record_store=store,
    )
    result = handler.fill(ModelJobLogFillRequest())
    assert (result.records_written, result.records_failed) == (1, 0)
    [record] = store.read(REPO, 1, HEAD)
    assert any(FAILING_TEST in line for line in record.digest_lines)
    assert record.failing_step == "Run uv run pytest tests/nodes/x.py"
    assert len(transport.sent) == 2  # the paging made no GitHub read
