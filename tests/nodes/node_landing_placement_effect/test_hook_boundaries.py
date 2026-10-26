# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Migrated probes keep their invocation and child Git environment boundaries."""

from __future__ import annotations

import subprocess

import pytest

from omnimarket.nodes.node_landing_placement_effect.handlers import (
    handler_landing_placement as handler,
)
from tests.nodes.node_landing_placement_effect.caller_fixtures import landing_github

pytestmark = pytest.mark.unit


def test_native_login_probe_is_rendered_by_delegation_boundary():
    from omnimarket.nodes.node_llm_delegation_call_effect import (
        claude_login_probe_script,
    )

    command = claude_login_probe_script(handler.TOKEN_HOST_CALL_S)
    assert command in handler.token_export()
    assert command == (
        'h=$(probe_bound 60 claude --print "Reply with the single word ok" '
        "--model sonnet --output-format text 2>&1); hrc=$?"
    )


def test_fixture_git_child_does_not_inherit_hook_repository(monkeypatch, tmp_path):
    location_keys = (
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_INDEX_FILE",
        "GIT_COMMON_DIR",
        "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    )
    for key in location_keys:
        monkeypatch.setenv(key, "/invoking-hook-repository")
    monkeypatch.setenv("PATH", "/fixture/bin")
    observed = {}

    def run(argv, **kwargs):
        observed.update(kwargs)
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(landing_github.subprocess, "run", run)
    landing_github._git_in(tmp_path)("status", "--porcelain")
    assert not set(location_keys).intersection(observed["env"])
    assert observed["env"]["PATH"] == "/fixture/bin"
