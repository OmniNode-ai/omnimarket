# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Unit tests for HandlerCiWatch with auto_fix (OMN-12114, OMN-28358).

All tests are offline: the status read is patched so no real gh CLI runs.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from omnimarket.nodes.node_ci_watch.handlers.handler_ci_watch import (
    EnumCiTerminalStatus,
    HandlerCiWatch,
    ModelCiFixCycle,
    ModelCiStatusFetch,
    ModelCiWatchCommand,
    ModelCiWatchResult,
    ModelFailedCheck,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_command(
    auto_fix: bool = False,
    max_fix_cycles: int = 3,
    pr_number: int = 42,
    repo: str = "OmniNode-ai/omnimarket",
    correlation_id: str = "test-corr-001",
) -> ModelCiWatchCommand:
    return ModelCiWatchCommand(
        pr_number=pr_number,
        repo=repo,
        correlation_id=correlation_id,
        auto_fix=auto_fix,
        max_fix_cycles=max_fix_cycles,
        dry_run=False,
    )


def _failed_checks(names: list[str]) -> list[ModelFailedCheck]:
    return [ModelFailedCheck(name=n, conclusion="failure") for n in names]


def _fetch(checks: list[ModelFailedCheck], summary: str = "") -> ModelCiStatusFetch:
    """Build a clean (no-query-error) CI status fetch result for mocking."""
    return ModelCiStatusFetch(
        failed_checks=checks, failure_summary=summary, query_error=None
    )


# ---------------------------------------------------------------------------
# auto_fix=False — unchanged path
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestAutoFixDisabled:
    """When auto_fix=False, failures return FAILED immediately."""

    def test_failed_without_auto_fix(self) -> None:
        handler = HandlerCiWatch()
        checks = _failed_checks(["lint / check"])

        with patch.object(
            handler,
            "_fetch_ci_status",
            return_value=_fetch(checks, "lint failed"),
        ):
            result = handler.handle(_make_command(auto_fix=False))

        assert result.terminal_status == EnumCiTerminalStatus.FAILED
        assert result.cycles == []
        assert result.auto_fix_status == ""
        assert result.failed_checks == checks

    def test_passed_without_auto_fix(self) -> None:
        handler = HandlerCiWatch()

        with patch.object(
            handler,
            "_fetch_ci_status",
            return_value=_fetch([], ""),
        ):
            result = handler.handle(_make_command(auto_fix=False))

        assert result.terminal_status == EnumCiTerminalStatus.PASSED
        assert result.cycles == []


# ---------------------------------------------------------------------------
# auto_fix=True — the cycle limit changes nothing
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestCycleLimitIgnored:
    """max_fix_cycles is still accepted and never produces a cycle."""

    @pytest.mark.parametrize("max_fix_cycles", [0, 1, 3])
    def test_any_cycle_limit_ends_failed(self, max_fix_cycles: int) -> None:
        handler = HandlerCiWatch()
        checks = _failed_checks(["test / run", "mypy / check"])

        with patch.object(
            handler, "_fetch_ci_status", return_value=_fetch(checks, "tests failed")
        ):
            result = handler.handle(
                _make_command(auto_fix=True, max_fix_cycles=max_fix_cycles)
            )

        assert result.terminal_status == EnumCiTerminalStatus.FAILED
        assert result.auto_fix_status == "repair_not_sent: no repair was sent"
        assert result.failed_checks == checks
        assert result.cycles == []


# ---------------------------------------------------------------------------
# Result model: new fields round-trip through JSON
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestModelRoundtrip:
    """New fields serialize cleanly."""

    def test_result_with_cycles_serializes(self) -> None:
        import json

        result = ModelCiWatchResult(
            correlation_id="abc",
            pr_number=7,
            repo="OmniNode-ai/omnimarket",
            terminal_status=EnumCiTerminalStatus.FIXED,
            auto_fix_status="fixed_after_1_cycle(s)",
            cycles=[
                ModelCiFixCycle(
                    cycle_number=1,
                    failed_checks_before=_failed_checks(["ci / lint"]),
                    failure_summary_before="ruff error",
                    dispatch_worker_name="worker-1",
                    dispatch_status="delegated:1",
                    failed_checks_after=[],
                    ci_green_after=True,
                )
            ],
        )
        data = json.loads(result.model_dump_json())
        assert data["terminal_status"] == "fixed"
        assert data["auto_fix_status"] == "fixed_after_1_cycle(s)"
        assert len(data["cycles"]) == 1
        assert data["cycles"][0]["ci_green_after"] is True

    def test_command_accepts_auto_fix_field(self) -> None:
        cmd = ModelCiWatchCommand(
            pr_number=1,
            repo="OmniNode-ai/omnimarket",
            correlation_id="x",
            auto_fix=True,
            max_fix_cycles=5,
        )
        assert cmd.auto_fix is True
        assert cmd.max_fix_cycles == 5

    def test_command_auto_fix_defaults_false(self) -> None:
        cmd = ModelCiWatchCommand(
            pr_number=1,
            repo="OmniNode-ai/omnimarket",
            correlation_id="x",
        )
        assert cmd.auto_fix is False


# ---------------------------------------------------------------------------
# auto_fix=True — no repair is sent, and the run says so (OMN-28358)
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestRepairNotSent:
    """Failed checks with auto_fix end FAILED at once; no repair is claimed."""

    def test_repair_not_sent_ends_failed(self) -> None:
        handler = HandlerCiWatch()
        checks = _failed_checks(["lint / check"])
        # A second, green read is on offer: a run that waits and re-polls
        # takes it and ends quickly, with the wrong status.
        reads = [_fetch(checks, "lint failed"), _fetch([])]

        with (
            patch.object(handler, "_fetch_ci_status", side_effect=reads) as fetch,
            patch("time.sleep") as sleep,
        ):
            result = handler.handle(_make_command(auto_fix=True))

        assert result.terminal_status == EnumCiTerminalStatus.FAILED
        assert result.failed_checks == checks
        assert result.failure_summary == "lint failed"
        assert result.cycles == []
        assert result.auto_fix_status.startswith("repair_not_sent")
        assert fetch.call_count == 1
        sleep.assert_not_called()


@pytest.mark.unit
class TestNoRepairArtifacts:
    """A run that asks for a fix leaves no spec, result or receipt behind."""

    def test_no_repair_artifacts(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("ONEX_STATE_DIR", str(tmp_path))
        handler = HandlerCiWatch()
        reads = [_fetch(_failed_checks(["lint / check"]), "lint failed"), _fetch([])]

        with (
            patch.object(handler, "_fetch_ci_status", side_effect=reads),
            patch("time.sleep"),
        ):
            try:
                handler.handle(_make_command(auto_fix=True))
            finally:
                # Checked even when the run raises: a repair request written
                # before an error is still a leftover.
                written = sorted(p.name for p in tmp_path.rglob("*") if p.is_file())
                assert written == []
