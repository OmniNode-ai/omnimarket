# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Host units start their program through the host store reader and carry no EnvironmentFile line (OMN-24239, OMN-27051).

The reader is omnibase_infra's runtime_host_store_env.py (omnibase_infra#6592): its ``--`` form starts the command only
when every name answers, and starts nothing otherwise. A unit that names its settings as store keys therefore renders its
ExecStart as the reader, the names, ``--`` and the program, with the program reachable only after the ``--``.
"""

from __future__ import annotations

import shlex
from pathlib import Path

import pytest

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    load_units,
)
from tests.nodes.node_host_installer_registry_units import (
    test_hook_cloud_forward_host_store_omn27051 as forward,
)

pytestmark = pytest.mark.unit


def test_hook_cloud_forward_starts_through_the_reader_with_no_environment_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert "environment_file" not in load_units()[forward.UNIT]
    service = forward._service(tmp_path)
    assert "EnvironmentFile" not in service
    exec_line = next(
        line for line in service.splitlines() if line.startswith("ExecStart=")
    )
    words = shlex.split(exec_line.removeprefix("ExecStart="))
    assert words[1].endswith("/runtime_host_store_env.py")
    assert words.index("--") > 2


def test_the_program_is_only_reachable_after_the_reader_separator(
    tmp_path: Path,
) -> None:
    """The reader starts the command after ``--`` only when every name answers; nothing sits before it that runs the program."""
    service = forward._service(tmp_path)
    exec_line = next(
        line for line in service.splitlines() if line.startswith("ExecStart=")
    )
    words = shlex.split(exec_line.removeprefix("ExecStart="))
    before = " ".join(words[: words.index("--")])
    assert "runtime_hook_cloud_forward_tick" not in before
    assert "uv" not in [Path(w).name for w in words[: words.index("--")]]
