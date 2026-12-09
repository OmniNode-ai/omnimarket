# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A run's own switches reach its tests (OMN-26620).

The OMN-26911 isolation in ``tests/conftest.py`` strips the ``ONEX_``,
``OMNIBASE_``, ``DELEGATION_`` and ``BIFROST_`` names a host binds at its own
deployment. ``ONEX_E2E_*`` and ``ONEX_TEST_*`` are not host bindings: the
installer workflow and the local Done gate set ``ONEX_E2E_REQUIRE_COMPLETE=1``
and ``ONEX_TEST_ONEX_WHEEL`` so that a skip fails the release proof. Stripped,
those runs skipped and passed. ``ONEX_COMBINED_HOOK_SOURCE`` names the hook
bundle the e2e proof runs against, so it is a run switch as well.
"""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from tests.conftest import _ambient_binding_names

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]

_SWITCHES = {
    "ONEX_E2E_REQUIRE_COMPLETE": "1",
    "ONEX_TEST_ONEX_WHEEL": "/wheels/omninode_onex.whl",
    "ONEX_COMBINED_HOOK_SOURCE": "/bundles/omniclaude",
}

_PROBE_TEST = textwrap.dedent(
    """\
    import os


    def test_the_run_switches_arrive_and_the_host_binding_does_not():
        assert os.environ.get("ONEX_E2E_REQUIRE_COMPLETE") == "1"
        assert os.environ.get("ONEX_TEST_ONEX_WHEEL") == "/wheels/omninode_onex.whl"
        assert os.environ.get("ONEX_COMBINED_HOOK_SOURCE") == "/bundles/omniclaude"
        assert "ONEX_WORKSPACE_CONFIG_ROOT" not in os.environ
    """
)


def test_run_switches_are_kept_and_host_bindings_are_still_stripped() -> None:
    environ = {
        **_SWITCHES,
        "ONEX_E2E_LANE": "lab",
        "ONEX_TEST_HOME": "/x",
        "ONEX_WORKSPACE_CONFIG_ROOT": "/x",
        "DELEGATION_ROUTING_OVERLAY_PATH": "/x",
    }
    assert sorted(_ambient_binding_names(environ)) == [
        "DELEGATION_ROUTING_OVERLAY_PATH",
        "ONEX_WORKSPACE_CONFIG_ROOT",
    ]


def test_a_test_under_the_suite_conftest_sees_the_run_switches(
    tmp_path: Path,
) -> None:
    probe = tmp_path / "probe"
    probe.mkdir()
    (probe / "conftest.py").write_text(
        'pytest_plugins = ["tests.conftest"]\n', encoding="utf-8"
    )
    (probe / "test_probe.py").write_text(_PROBE_TEST, encoding="utf-8")
    workspace = tmp_path / "workspace_config_root"
    workspace.mkdir()
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            str(probe),
            "--rootdir",
            str(probe),
            "-c",
            os.devnull,
            "-q",
            "-n",
            "0",
            "-p",
            "no:randomly",
            "-p",
            "no:cacheprovider",
        ],
        env={
            "PATH": os.environ["PATH"],
            "HOME": str(tmp_path / "home"),
            "PYTHONPATH": str(REPO_ROOT),
            "ONEX_WORKSPACE_CONFIG_ROOT": str(workspace),
            **_SWITCHES,
        },
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "1 passed" in result.stdout
