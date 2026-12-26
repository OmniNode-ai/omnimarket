# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The pipx install under test is the pip backend on any runner's pipx.

A newer pipx builds its environments with uv when it can, and refuses the
pinned CI uv ("pipx needs uv>=0.9.17"). The helper passes pip options and
means a pip install, so it says so.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.nodes.node_release_candidate_verify_effect import support

pytestmark = pytest.mark.unit


def test_pipx_is_told_to_use_pip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[list[str], dict[str, str]]] = []

    def record(args: list[str], env: dict[str, str] | None = None) -> None:
        calls.append((args, dict(env or {})))

    monkeypatch.setattr(support.shutil, "which", lambda _: "/usr/bin/pipx")
    monkeypatch.setattr(support, "_run", record)
    monkeypatch.setattr(support, "pip_wheel_dir", lambda base: base)

    support.install_pipx(tmp_path, tmp_path)

    assert [args[:2] for args, _ in calls] == [["pipx", "install"], ["pipx", "inject"]]
    assert [env.get("PIPX_DEFAULT_BACKEND") for _, env in calls] == ["pip", "pip"]
