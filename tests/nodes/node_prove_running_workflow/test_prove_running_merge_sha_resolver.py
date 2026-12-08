# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The merge sha resolver: a binary with no scm group fails the step once, never one unread row per change."""

from __future__ import annotations

import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from omnimarket.models.integration_reading import (
    EnumIntegrationGapClass,
    EnumIntegrationState,
    ModelIntegrationReading,
    ModelIntegrationReadingBatch,
)
from omnimarket.nodes.node_prove_running_workflow.handlers import (
    HandlerProveRunningStarter,
)
from omnimarket.nodes.node_prove_running_workflow.handlers.prove_running_merge_sha import (
    CliMergeShaResolver,
    MergeShaToolError,
)
from omnimarket.nodes.node_prove_running_workflow.models import (
    ModelProveRunningStartRequest,
)

pytestmark = pytest.mark.unit

SHA = "a" * 40


def _bin(tmp_path: Path, body: str, name: str = "fake-onex") -> str:
    path = tmp_path / name
    path.write_text("#!/bin/sh\n" + body + "\n")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return str(path)


def test_scm_bin_without_scm_group_raises(tmp_path: Path) -> None:
    binary = _bin(tmp_path, "echo 'Error: No such command scm' >&2; exit 2")
    with pytest.raises(MergeShaToolError, match="No such command"):
        CliMergeShaResolver("OmniNode-ai", scm_bin=binary).merge_sha("omnimarket", 1)


def test_exit_two_raises_even_without_the_words(tmp_path: Path) -> None:
    binary = _bin(tmp_path, "exit 2")
    with pytest.raises(MergeShaToolError):
        CliMergeShaResolver("OmniNode-ai", scm_bin=binary).merge_sha("omnimarket", 1)


def test_scm_bin_reads_the_sha(tmp_path: Path) -> None:
    out = f'{{"result":{{"merged":true,"merge_commit_sha":"{SHA}"}}}}'
    binary = _bin(tmp_path, f"echo '{out}'")
    assert CliMergeShaResolver("OmniNode-ai", scm_bin=binary).merge_sha("r", 1) == SHA


def test_pr_not_found_is_none(tmp_path: Path) -> None:
    out = '{"result":{"merged":false,"merge_commit_sha":null}}'
    binary = _bin(tmp_path, f"echo '{out}'")
    assert CliMergeShaResolver("OmniNode-ai", scm_bin=binary).merge_sha("r", 1) is None
    binary = _bin(tmp_path, "echo 'pull request not found'; exit 1", "nf")
    assert CliMergeShaResolver("OmniNode-ai", scm_bin=binary).merge_sha("r", 1) is None


def test_batch_with_broken_binary_fails_one_step_not_one_row_per_change(
    tmp_path: Path,
) -> None:
    binary = _bin(tmp_path, "echo 'No such command' >&2; exit 2")
    t0 = datetime(2026, 11, 16, 12, tzinfo=UTC)
    readings = tuple(
        ModelIntegrationReading(
            repository="omnimarket",
            number=n,
            title=f"change {n}",
            merged_at=t0 - timedelta(hours=n),
            target="dev runtime",
            state=EnumIntegrationState.NOT_RUNNING,
            gap_class=EnumIntegrationGapClass.RUNTIME_BEHIND,
            gap="not in the build",
            step="roll dev",
            read_at=t0,
            origin="t",
        )
        for n in (1, 2, 3)
    )
    request = ModelProveRunningStartRequest(
        batch=ModelIntegrationReadingBatch(as_of=t0, origin="t", readings=readings)
    )
    with pytest.raises(MergeShaToolError):
        HandlerProveRunningStarter(
            CliMergeShaResolver("OmniNode-ai", scm_bin=binary)
        ).handle(request)
