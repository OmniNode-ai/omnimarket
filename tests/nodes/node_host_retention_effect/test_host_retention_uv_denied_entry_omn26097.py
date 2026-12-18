# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A prune stopped by an entry it cannot remove names that entry (OMN-26097).

Read on a lab host on 2026-12-18: a root process had written 4,794 entries into the user's uv cache, uv stopped the
whole prune at the first one, and the pass recorded only ``<cache>: OSError``, so nothing said which file to repair.
The adapter now raises a PermissionError whose filename is the entry.
"""

from __future__ import annotations

import errno
import subprocess

import pytest

from omnimarket.nodes.node_host_retention_effect.handlers.host_retention_ports import (
    ProcessUvCache,
    UvCacheInUseError,
)

pytestmark = pytest.mark.unit

ENTRY = "/c/uv/wheels-v5/pypi/anthropic/1.5.0-py3-none-any"
# uv 0.13.6's own words on the lab host, the entry path replaced.
DENIED_STDERR = (
    "Pruning cache at: /c/uv\n"
    "error: Failed to prune cache at: /c/uv\n"
    f"  cause: failed to remove file `{ENTRY}`: Permission denied (os error 13)\n"
)


def test_a_prune_stopped_by_an_unremovable_entry_names_the_entry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda argv, **_kw: subprocess.CompletedProcess(argv, 2, "", DENIED_STDERR),
    )

    with pytest.raises(PermissionError) as raised:
        ProcessUvCache().prune("uv", "/c/uv", False, 60)

    assert raised.value.filename == ENTRY
    assert raised.value.errno == errno.EACCES
    assert not isinstance(raised.value, UvCacheInUseError)


def test_control_an_unrecognised_prune_failure_is_a_plain_os_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda argv, **_kw: subprocess.CompletedProcess(argv, 2, "", "error: boom"),
    )

    with pytest.raises(OSError, match="boom") as raised:
        ProcessUvCache().prune("uv", "/c/uv", False, 60)

    assert not isinstance(raised.value, PermissionError)
