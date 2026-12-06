# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The dispatch venv is judged against omnimarket's own declared floors (OMN-19998).

The dispatch venv is built from the infra lock and omnimarket is installed
into it with no dependencies, so a dist the lock pins below a floor that
omnimarket declares (textual 0.89.1 under a textual floor) matches its build
lock and was reported healthy while the TUI crashed.
"""

from pathlib import Path

import pytest

from tests.test_host_reconcile_effect import (
    RecordingEvaluator,
    RecordingPublisher,
    command,
    handler,
    setup_workspace,
)

pytestmark = pytest.mark.unit

SURFACE = "venv:omnimarket-floor"


def _declare(root: Path, *requirements: str) -> None:
    deps = ", ".join(f'"{r}"' for r in requirements)
    (root / "omnimarket/pyproject.toml").write_text(
        f"[project]\nname = 'omnimarket'\nversion = '0'\ndependencies = [{deps}]\n",
        encoding="utf-8",
    )


def _install(root: Path, dist: str, version: str) -> None:
    sp = root / ".onex-dispatch-venv/lib/python3.12/site-packages"
    (sp / f"{dist}-{version}.dist-info").mkdir()


def _surface(result, surface: str):
    return next((s for s in result.surfaces if s.surface == surface), None)


def test_installed_dist_below_a_declared_floor_is_unhealthy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = setup_workspace(tmp_path, monkeypatch)
    _declare(root, "textual>=8.0.0,<9.0.0")
    _install(root, "textual", "0.89.1")
    result = handler(RecordingEvaluator(), RecordingPublisher()).handle(
        command(root, "check")
    )
    surface = _surface(result, SURFACE)
    assert surface is not None
    assert surface.verdict == "UNHEALTHY"
    assert "textual" in surface.detail
    assert "0.89.1" in surface.detail
    assert "8.0.0" in surface.detail
    assert result.exit_code == 2


def test_installed_dist_at_the_floor_is_not_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = setup_workspace(tmp_path, monkeypatch)
    _declare(root, "textual>=8.0.0,<9.0.0")
    _install(root, "textual", "8.2.8")
    result = handler(RecordingEvaluator(), RecordingPublisher()).handle(
        command(root, "check")
    )
    assert _surface(result, SURFACE) is None


def test_dist_not_installed_or_undeclared_is_not_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = setup_workspace(tmp_path, monkeypatch)
    _declare(root, "textual>=8.0.0,<9.0.0")
    _install(root, "rich", "1.0.0")
    result = handler(RecordingEvaluator(), RecordingPublisher()).handle(
        command(root, "check")
    )
    assert _surface(result, SURFACE) is None


def test_no_declared_requirements_file_is_skipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = setup_workspace(tmp_path, monkeypatch)
    _install(root, "textual", "0.89.1")
    result = handler(RecordingEvaluator(), RecordingPublisher()).handle(
        command(root, "check")
    )
    assert _surface(result, SURFACE) is None
