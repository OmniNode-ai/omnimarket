# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Exercise the CLI's export writer through the real local store protocol."""

import io
import stat
from datetime import UTC, datetime
from pathlib import Path

import pytest

import omnimarket.models.agent_performance_review.model_agent_performance_review_store_entry as entry
from omnimarket.models.agent_performance_review.model_agent_performance_review_records import (
    ModelAgentPerformanceReviewExportLine,
)
from omnimarket.nodes.node_agent_performance_review_form_effect.cli import (
    export_reviews,
)
from tests.agent_performance_review.fixtures import submission_body
from tests.nodes.node_agent_performance_review_form_effect.local_store_fixture import (
    LocalSQLiteStore,
    seed_review,
)

pytestmark = pytest.mark.unit


class FixedClock:
    def now(self) -> datetime:
        return datetime(2026, 1, 1, tzinfo=UTC)


def _seed(store: LocalSQLiteStore, key: str, *, skipped: bool) -> None:
    token = seed_review(
        store,
        request_id=key,
        title="Résumé\n" + key,
        goal="Proofread both sections",
        result="Checked both sections",
    )
    store.handle(
        entry.ModelAgentPerformanceReviewStoreRequest.model_validate(
            {
                "body": {
                    "operation": "save_review",
                    "token": token,
                    "now": store.clock.now(),
                    "submission": {"skip": True}
                    if skipped
                    else {**submission_body(), "revision": 2},
                }
            }
        )
    )


def test_private_file_and_stdout_round_trip_multiple_pages(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = LocalSQLiteStore(tmp_path / "state", clock=FixedClock())
    _seed(store, "reviewed", skipped=False)
    _seed(store, "skipped", skipped=True)
    path = tmp_path / "reviews.jsonl"
    export_reviews(store, out=path, page_size=1)
    assert capsys.readouterr().out == ""
    assert list(tmp_path.glob(".apr-export-*")) == []
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    raw = path.read_text(encoding="utf-8")
    assert raw.endswith("\n")
    lines = [
        ModelAgentPerformanceReviewExportLine.model_validate_json(line)
        for line in raw.splitlines()
    ]
    assert len(lines) == 2
    by_request = {line.request_id: line for line in lines}
    reviewed = by_request["reviewed"]
    assert reviewed.title == "Résumé\nreviewed"
    assert reviewed.review is not None
    assert reviewed.review.rubric_version == "v1"
    assert reviewed.review.ratings.model_dump() == submission_body()["ratings"]
    assert by_request["skipped"].review is None
    assert by_request["skipped"].skip_count == 1
    export_reviews(store, page_size=1)
    assert capsys.readouterr().out == raw


def test_empty_store_produces_empty_private_file(tmp_path: Path) -> None:
    store = LocalSQLiteStore(tmp_path / "state", clock=FixedClock())
    out = tmp_path / "empty.jsonl"
    export_reviews(store, out=out)
    assert out.read_bytes() == b""
    assert stat.S_IMODE(out.stat().st_mode) == 0o600


class FailingSecondPage(LocalSQLiteStore):
    def handle(
        self, request: entry.ModelAgentPerformanceReviewStoreRequest
    ) -> entry.ModelAgentPerformanceReviewStoreResult:
        body = request.body
        if (
            isinstance(body, entry.ModelAgentPerformanceReviewStoreExportRequest)
            and body.after_task_id is not None
        ):
            raise OSError("Second page unavailable")
        return super().handle(request)


def test_second_page_failure_publishes_neither_file_nor_stdout(tmp_path: Path) -> None:
    store = FailingSecondPage(tmp_path / "state", clock=FixedClock())
    _seed(store, "one", skipped=True)
    _seed(store, "two", skipped=True)
    path = tmp_path / "reviews.jsonl"
    stream = io.StringIO()
    for out in (path, None):
        with pytest.raises(OSError, match="Second page"):
            export_reviews(store, out=out, stdout=stream, page_size=1)
    assert set(tmp_path.iterdir()) == {store.overlay.data_dir}
    assert stream.getvalue() == ""


def test_existing_file_database_and_symlink_survive_export(tmp_path: Path) -> None:
    store = LocalSQLiteStore(tmp_path / "state", clock=FixedClock())
    _seed(store, "retained", skipped=True)
    document = tmp_path / "notes"
    document.write_text("existing document", encoding="utf-8")
    link = tmp_path / "alias"
    link.symlink_to(document)
    for out in (
        document,
        link,
        store.overlay.data_dir / "agent_performance_review.sqlite",
    ):
        with pytest.raises(FileExistsError):
            export_reviews(store, out=out)
    assert link.is_symlink()
    assert document.read_text(encoding="utf-8") == "existing document"
    stream = io.StringIO()
    export_reviews(store, stdout=stream)
    record = ModelAgentPerformanceReviewExportLine.model_validate_json(
        stream.getvalue()
    )
    assert record.request_id == "retained"


def test_stdout_staging_is_removed_on_success_and_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import tempfile

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    store = FailingSecondPage(tmp_path / "state", clock=FixedClock())
    _seed(store, "one", skipped=True)
    _seed(store, "two", skipped=True)
    with pytest.raises(OSError, match="Second page"):
        export_reviews(store, stdout=io.StringIO(), page_size=1)
    assert list(tmp_path.glob(".apr-export-*")) == []
    healthy = LocalSQLiteStore(tmp_path / "state", clock=FixedClock())
    out = io.StringIO()
    export_reviews(healthy, stdout=out, page_size=1)
    assert out.getvalue()
    assert list(tmp_path.glob(".apr-export-*")) == []

    class BrokenOutput(io.StringIO):
        def write(self, _data: str) -> int:
            raise OSError("output failed")

    with pytest.raises(OSError, match="output failed"):
        export_reviews(healthy, stdout=BrokenOutput(), page_size=1)
    assert list(tmp_path.glob(".apr-export-*")) == []
