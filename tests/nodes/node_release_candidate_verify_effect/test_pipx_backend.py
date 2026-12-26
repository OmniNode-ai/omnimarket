# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The pipx installs under test are offline pip installs on any runner's pipx.

A newer pipx builds its environments with uv when it can, and refuses the
pinned CI uv ("pipx needs uv>=0.9.17"). It also upgrades the shared pip of a
fresh PIPX_HOME, which an offline wheel directory cannot serve. The helpers
pass pip options and mean an offline pip install, so both calls say so.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from tests.nodes.node_release_candidate_verify_effect import support

pytestmark = pytest.mark.unit


def _record_pipx_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> list[tuple[list[str], dict[str, str]]]:
    calls: list[tuple[list[str], dict[str, str]]] = []

    def record(args: list[str], env: dict[str, str] | None = None) -> None:
        calls.append((args, dict(env or {})))
        if env and args[:2] == ["pipx", "install"]:
            launcher = Path(env["PIPX_HOME"]) / "venvs" / "omnibase-core" / "bin"
            launcher.mkdir(parents=True, exist_ok=True)
            (launcher / "onex").write_text(f"#!{launcher / 'python'}\n")

    monkeypatch.setattr(support, "_run", record)
    monkeypatch.setattr(support, "pip_wheel_dir", lambda base: base)
    return calls


def _assert_offline_pip(calls: list[tuple[list[str], dict[str, str]]]) -> None:
    for args, env in calls:
        assert env.get("PIPX_DEFAULT_BACKEND") == "pip", args
        assert env.get("PIPX_DISABLE_SHARED_LIBS_AUTO_UPGRADE") == "1", args


def test_pipx_install_is_an_offline_pip_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _record_pipx_calls(monkeypatch)
    monkeypatch.setattr(support.shutil, "which", lambda _: "/usr/bin/pipx")

    support.install_pipx(tmp_path, tmp_path)

    assert [args[:2] for args, _ in calls] == [["pipx", "install"], ["pipx", "inject"]]
    _assert_offline_pip(calls)


def test_pipx_template_installs_are_offline_pip_installs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _record_pipx_calls(monkeypatch)
    monkeypatch.setattr(
        support.subprocess,
        "run",
        lambda args, **_: subprocess.CompletedProcess(args, 0, "1.16.7\n", ""),
    )

    support.pipx_templates_from_stub_installs(tmp_path, tmp_path)

    assert [args[:2] for args, _ in calls] == [["pipx", "install"]] * 2
    _assert_offline_pip(calls)
