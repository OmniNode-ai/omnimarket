# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The scheduled tick entry for the host retention node: host name, class default, exit codes, heartbeat."""

from __future__ import annotations

import json
from pathlib import Path
from typing import cast

import pytest

from omnimarket.nodes.node_host_retention_effect.handlers.handler_host_retention import (
    HandlerHostRetention,
)
from omnimarket.nodes.node_host_retention_effect.models.model_host_retention import (
    ModelHostRetentionRequest,
    ModelHostRetentionResult,
    ModelRetentionItem,
)
from omnimarket.nodes.node_host_retention_effect.runtime_host_retention_tick import (
    main,
)

pytestmark = pytest.mark.unit


class FakeHandler:
    """Return a canned result and record the request."""

    def __init__(self, result: ModelHostRetentionResult) -> None:
        self.result = result
        self.requests: list[ModelHostRetentionRequest] = []

    def handle(self, request: ModelHostRetentionRequest) -> ModelHostRetentionResult:
        self.requests.append(request)
        return self.result


def _as_handler(fake: FakeHandler) -> HandlerHostRetention:
    return cast(HandlerHostRetention, fake)


def _ok(host: str = "h-test", errors: tuple[str, ...] = ()) -> ModelHostRetentionResult:
    return ModelHostRetentionResult(
        host=host, dry_run=False, status="ok", errors=errors
    )


def _line(capsys: pytest.CaptureFixture[str]) -> dict[str, object]:
    parsed = json.loads(capsys.readouterr().out)
    assert isinstance(parsed, dict)
    return parsed


def test_probe_answers_before_anything_loads(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("ONEX_HOST_NAME", raising=False)
    assert main(["--probe"]) == 0
    assert _line(capsys) == {"status": "probe_ok"}


def test_host_comes_from_the_environment_and_the_default_classes_run(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("ONEX_HOST_NAME", "h-test")
    handler = FakeHandler(_ok())
    assert main([], handler=_as_handler(handler)) == 0
    assert [
        (r.host_name, r.classes, r.dry_run, r.lane_run_roots_only)
        for r in handler.requests
    ] == [
        ("h-test", ("lane_results",), False, True),
        ("h-test", ("pre_commit_store",), False, True),
        ("h-test", ("uv_cache",), False, True),
    ]
    line = _line(capsys)
    assert line["status"] == "ok"
    assert line["host"] == "h-test"
    assert line["classes"] == ["lane_results", "pre_commit_store", "uv_cache"]


def test_the_cheapest_largest_gain_class_runs_first_and_each_class_has_its_own_budget(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("ONEX_HOST_NAME", "h-test")
    handler = FakeHandler(_ok())
    assert main([], handler=_as_handler(handler)) == 0
    assert handler.requests[0].classes == ("lane_results",)
    budgets = [r.class_budget_seconds for r in handler.requests]
    assert all(b > 0 for b in budgets)
    # Together the budgets fit inside the unit's 3600 s limit, so no class can starve another.
    assert sum(budgets) < 3600
    capsys.readouterr()


def test_a_class_that_fails_does_not_stop_the_classes_after_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("ONEX_HOST_NAME", "h-test")

    class FirstFails(FakeHandler):
        def handle(
            self, request: ModelHostRetentionRequest
        ) -> ModelHostRetentionResult:
            self.requests.append(request)
            if request.classes == ("lane_results",):
                return _ok(errors=("lane-runs: time budget spent",))
            return self.result

    handler = FirstFails(_ok())
    assert main([], handler=_as_handler(handler)) == 3
    assert [r.classes for r in handler.requests] == [
        ("lane_results",),
        ("pre_commit_store",),
        ("uv_cache",),
    ]
    line = _line(capsys)
    assert line["errors"] == ["lane-runs: time budget spent"]


def test_every_removed_item_is_written_to_the_run_log_as_it_happens(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("ONEX_HOST_NAME", "h-test")

    class Removing(FakeHandler):
        on_removed: object = None

        def handle(
            self, request: ModelHostRetentionRequest
        ) -> ModelHostRetentionResult:
            self.requests.append(request)
            assert callable(self.on_removed)
            self.on_removed("lane-runs", "/runs/rlane-old-aaaa", 4096)
            return self.result

    assert main([], handler=_as_handler(Removing(_ok()))) == 0
    lines = [json.loads(x) for x in capsys.readouterr().out.splitlines()]
    removed = [x for x in lines if x.get("event") == "removed"]
    assert removed[0] == {
        "event": "removed",
        "class": "lane-runs",
        "path": "/runs/rlane-old-aaaa",
        "bytes": 4096,
    }
    assert lines[-1]["status"] == "ok"


def test_an_explicit_class_runs_alone_and_without_the_lane_run_roots_restriction(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("ONEX_HOST_NAME", "h-test")
    handler = FakeHandler(_ok())
    assert main(["--class", "lane_results"], handler=_as_handler(handler)) == 0
    assert [(r.classes, r.lane_run_roots_only) for r in handler.requests] == [
        (("lane_results",), False)
    ]
    capsys.readouterr()


def test_the_host_option_wins_and_dry_run_reaches_the_request(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("ONEX_HOST_NAME", "from-env")
    handler = FakeHandler(_ok("from-option"))
    assert (
        main(["--host", "from-option", "--dry-run"], handler=_as_handler(handler)) == 0
    )
    assert handler.requests[0].host_name == "from-option"
    assert handler.requests[0].dry_run is True
    assert _line(capsys)["host"] == "from-option"


def test_an_unnamed_host_exits_3_and_runs_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("ONEX_HOST_NAME", raising=False)
    handler = FakeHandler(_ok())
    assert main([], handler=_as_handler(handler)) == 3
    assert handler.requests == []
    assert _line(capsys)["status"] == "host_unnamed"


def test_a_refused_pass_exits_2_and_names_the_refusal(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("ONEX_HOST_NAME", "h-test")
    refused = ModelHostRetentionResult(
        host="h-test", dry_run=False, status="refused", refusals=("cap too low",)
    )
    assert main([], handler=_as_handler(FakeHandler(refused))) == 2
    line = _line(capsys)
    assert line["status"] == "refused"
    assert line["refusals"] == ["cap too low"]


def test_a_pass_with_errors_exits_3(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("ONEX_HOST_NAME", "h-test")
    assert main([], handler=_as_handler(FakeHandler(_ok(errors=("boom",))))) == 3
    assert _line(capsys)["errors"] == ["boom"]


def test_an_unreadable_overlay_is_a_refusal_exit_2_without_a_traceback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("ONEX_HOST_NAME", "h-test")
    monkeypatch.setenv("ONEX_HOST_RETENTION_OVERLAY", str(tmp_path / "absent.yaml"))
    monkeypatch.delenv("ONEX_SKILL_OVERLAY_ROOTS", raising=False)
    assert main([]) == 2
    line = _line(capsys)
    assert line["status"] == "refused"
    assert "unreadable" in str(line["refusals"])


def test_the_heartbeat_records_the_exit_code_and_the_line(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("ONEX_HOST_NAME", "h-test")
    state = tmp_path / "state"
    assert (
        main(["--state-dir", str(state)], handler=_as_handler(FakeHandler(_ok()))) == 0
    )
    beat = json.loads(next(state.iterdir()).read_text(encoding="utf-8"))
    assert beat["exit_code"] == 0
    assert beat["result"]["host"] == "h-test"


def test_a_dry_run_prints_one_would_remove_line_per_proposed_item(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("ONEX_HOST_NAME", "h-test")
    result = ModelHostRetentionResult(
        host="h-test",
        dry_run=True,
        status="ok",
        items=(
            ModelRetentionItem(
                class_name="lane_results",
                path="/runs/ended-lane",
                bytes=7,
                action="remove",
            ),
        ),
    )
    handler = FakeHandler(result)
    assert (
        main(["--dry-run", "--class", "lane_results"], handler=_as_handler(handler))
        == 0
    )
    lines = [json.loads(raw) for raw in capsys.readouterr().out.splitlines()]
    assert lines[0] == {
        "event": "would_remove",
        "class": "lane_results",
        "path": "/runs/ended-lane",
        "bytes": 7,
        "action": "remove",
    }
    assert lines[-1]["status"] == "ok"


def test_a_real_run_prints_no_would_remove_line(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("ONEX_HOST_NAME", "h-test")
    handler = FakeHandler(_ok())
    assert main([], handler=_as_handler(handler)) == 0
    assert "would_remove" not in capsys.readouterr().out


def test_the_walk_is_bounded_with_a_cap_and_a_cursor_in_the_state_dir(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("ONEX_HOST_NAME", "h-test")
    handler = FakeHandler(_ok())
    assert main(["--state-dir", str(tmp_path)], handler=_as_handler(handler)) == 0
    first = handler.requests[0]
    assert first.max_entries_per_class > 0
    assert first.resume_cursor_file == str(tmp_path / "host-retention-cursor.json")
    capsys.readouterr()


def test_the_class_budget_and_the_entry_cap_are_settings(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("ONEX_HOST_NAME", "h-test")
    monkeypatch.setenv("ONEX_HOST_RETENTION_BUDGET_LANE_RESULTS", "123")
    monkeypatch.setenv("ONEX_HOST_RETENTION_MAX_ENTRIES", "7")
    handler = FakeHandler(_ok())
    assert main(["--state-dir", str(tmp_path)], handler=_as_handler(handler)) == 0
    by_class = {r.classes[0]: r for r in handler.requests}
    assert by_class["lane_results"].class_budget_seconds == 123
    assert by_class["pre_commit_store"].class_budget_seconds == 300
    assert all(r.max_entries_per_class == 7 for r in handler.requests)
    capsys.readouterr()
