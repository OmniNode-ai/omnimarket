# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A host's overlay bindings never reach the unit suite (OMN-26911).

A lab host exports ``DELEGATION_ROUTING_OVERLAY_PATH`` and
``ONEX_WORKSPACE_CONFIG_ROOT`` at its own deployment. The autouse isolation in
``tests/conftest.py`` strips every ``ONEX_``, ``OMNIBASE_``, ``DELEGATION_`` and
``BIFROST_`` variable the suite does not set itself, so the committed contract
loads whatever the host carries.
"""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from tests.conftest import _SUITE_BOUND_ENV_NAMES, _ambient_binding_names

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]

# An overlay that ADDS a local backend and states too little to be a complete one.
_INCOMPLETE_OVERLAY = textwrap.dedent(
    """\
    schema_version: delegation_routing_overlay.v1
    local_endpoints:
      backends:
        - backend_id: local-host-planted
          provider: local
          endpoint_url: http://127.0.0.1:9/v1/chat/completions
          model_name: planted-model
          tier: local
    """
)

_LOAD_PLACEMENTS = textwrap.dedent(
    """\
    from omnimarket.handlers.routing.backend_placement import (
        load_bound_bifrost_placements,
    )

    print("PLACED", len(load_bound_bifrost_placements()))
    """
)

_PROBE_TEST = textwrap.dedent(
    """\
    import os

    from omnimarket.handlers.routing.backend_placement import (
        load_bound_bifrost_placements,
    )


    def test_committed_contract_loads_with_the_host_overlay_planted():
        assert "DELEGATION_ROUTING_OVERLAY_PATH" not in os.environ
        assert "ONEX_WORKSPACE_CONFIG_ROOT" not in os.environ
        assert load_bound_bifrost_placements()
    """
)


def _planted_env(tmp_path: Path) -> dict[str, str]:
    overlay = tmp_path / "planted_overlay.yaml"
    overlay.write_text(_INCOMPLETE_OVERLAY, encoding="utf-8")
    workspace = tmp_path / "workspace_config_root"
    workspace.mkdir()
    return {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path / "home"),
        "PYTHONPATH": str(REPO_ROOT),
        "DELEGATION_ROUTING_OVERLAY_PATH": str(overlay),
        "ONEX_WORKSPACE_CONFIG_ROOT": str(workspace),
    }


def _bare_env(tmp_path: Path) -> dict[str, str]:
    from omnimarket.adapters.llm.bifrost.config_loader_bifrost_delegation import (
        _DEFAULT_CONFIG_PATH,
    )

    return {
        **_planted_env(tmp_path),
        "BIFROST_CONTRACT_PATH": str(_DEFAULT_CONFIG_PATH),
    }


def test_planted_overlay_breaks_the_loader_without_the_isolation(
    tmp_path: Path,
) -> None:
    """Positive control: the planted overlay really is refused when nothing strips it."""
    result = subprocess.run(
        [sys.executable, "-c", _LOAD_PLACEMENTS],
        env=_bare_env(tmp_path),
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "OverlayBackendIncompleteError" in result.stderr


def test_committed_contract_loads_under_the_suite_isolation(tmp_path: Path) -> None:
    """The same planted bindings, under the suite's own conftest, change nothing."""
    probe = tmp_path / "probe"
    probe.mkdir()
    (probe / "conftest.py").write_text(
        'pytest_plugins = ["tests.conftest"]\n', encoding="utf-8"
    )
    (probe / "test_probe.py").write_text(_PROBE_TEST, encoding="utf-8")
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
        env=_planted_env(tmp_path),
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "1 passed" in result.stdout


def test_every_binding_prefix_is_stripped_but_the_suite_bound_names() -> None:
    environ = {
        "DELEGATION_ROUTING_OVERLAY_PATH": "/x",
        "ONEX_WORKSPACE_CONFIG_ROOT": "/x",
        "OMNIBASE_INTERNAL_HOME": "/x",
        "BIFROST_OVERLAY_PATH": "/x",
        "PATH": "/bin",
        **dict.fromkeys(_SUITE_BOUND_ENV_NAMES, "/x"),
    }
    assert sorted(_ambient_binding_names(environ)) == [
        "BIFROST_OVERLAY_PATH",
        "DELEGATION_ROUTING_OVERLAY_PATH",
        "OMNIBASE_INTERNAL_HOME",
        "ONEX_WORKSPACE_CONFIG_ROOT",
    ]


def test_the_home_the_suite_binds_is_a_directory_a_child_can_start_in() -> None:
    """A handler that launches a child with ``cwd=Path.home()`` must find that directory."""
    home = Path(os.environ["HOME"])
    assert home.is_dir()
    assert Path.home() == home
    assert Path(os.environ["OMNI_HOME"]).is_dir()
