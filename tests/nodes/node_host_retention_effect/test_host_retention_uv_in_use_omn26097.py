# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A uv cache another uv process uses is kept, not a failed pass (OMN-26097).

Measured 2026-12-18 on a lab host: two `uv run` processes held the cache lock shared (/proc/locks: FLOCK ADVISORY READ), and
uv takes it exclusive for `uv cache prune`, so the prune printed "Cache is currently in-use, waiting for other uv processes
to finish", waited out uv's 300 s lock timeout and exited 2. The pass recorded "<cache>: OSError" and the unit exited 3
every six hours on two lab hosts, and the prune never ran. The adapter bounds the wait and names an in-use cache; the
pass keeps it with the reason store_locked and still runs the cap.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_host_retention_effect.handlers.host_retention_ports import (
    PRUNE_LOCK_WAIT_S,
    ProcessUvCache,
    UvCacheInUseError,
)
from tests.nodes.node_host_retention_effect.host_retention_fakes import (
    FakeUv,
    make_ports,
    run,
)

pytestmark = pytest.mark.unit

GIB = 2**30
# uv 0.11.32's own words, recorded on a scratch cache with one `uv run` holding it.
IN_USE_STDERR = (
    "Cache is currently in-use, waiting for other uv processes to finish (use `--force` to override)\n"
    "error: Timeout (4s) when waiting for lock on `/c/uv-cache` at `/c/uv-cache/.lock`, "
    "is another uv process running? You can set `UV_LOCK_TIMEOUT` to increase the timeout.\n"
)


class InUseUv(FakeUv):
    def prune(self, uv_binary: str, cache_dir: str, ci: bool, timeout_s: float) -> None:
        raise UvCacheInUseError(IN_USE_STDERR)


def _fields(tmp_path: Path) -> dict[str, Any]:
    cache = tmp_path / "uv-cache"
    cache.mkdir(exist_ok=True)
    return {
        "uv_caches": [
            {
                "path": str(cache),
                "uv_binary": "uv",
                "min_gib": 1,
                "ci_prune": False,
                "timeout_seconds": 60,
            }
        ]
    }


def test_the_adapter_bounds_the_lock_wait_and_names_an_in_use_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[dict[str, str]] = []

    def fake(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        seen.append(kwargs["env"])
        return subprocess.CompletedProcess(argv, 2, "", IN_USE_STDERR)

    monkeypatch.setattr(subprocess, "run", fake)

    with pytest.raises(UvCacheInUseError):
        ProcessUvCache().prune("uv", "/c/uv-cache", False, 600)
    assert seen[0]["UV_LOCK_TIMEOUT"] == str(PRUNE_LOCK_WAIT_S)
    assert PRUNE_LOCK_WAIT_S < 300


def test_control_any_other_prune_failure_stays_an_os_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda argv, **_kw: subprocess.CompletedProcess(argv, 2, "", "error: boom"),
    )
    with pytest.raises(OSError, match="boom") as raised:
        ProcessUvCache().prune("uv", "/c/uv-cache", False, 60)
    assert not isinstance(raised.value, UvCacheInUseError)


def test_an_in_use_cache_is_kept_and_the_pass_has_no_error(tmp_path: Path) -> None:
    result = run(
        tmp_path,
        _fields(tmp_path),
        ports=make_ports(uv=InUseUv(size=5 * GIB, after=5 * GIB)),
    )

    assert not result.errors
    assert [(k.path, k.reason) for k in result.kept] == [
        (str(tmp_path / "uv-cache"), "store_locked")
    ]


def test_control_a_failing_prune_is_still_an_error(tmp_path: Path) -> None:
    result = run(
        tmp_path,
        _fields(tmp_path),
        ports=make_ports(uv=FakeUv(size=5 * GIB, fail=True)),
    )

    assert any("OSError" in e for e in result.errors)
