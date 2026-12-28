# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A failed lab update's STATUS row records the lines that name the failure (OMN-28135).

From 2026-12-21T14:35Z to 18:17Z the scheduled lab update on the lab host failed at its apply step 22 times and every row held only
the first stderr line, a NOTE about delegation rows. The fixture is the recorded stderr of one of those runs: the NOTE
first, the ``FATAL`` line last.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

import pytest

from omnimarket.models.lab_rollout.model_lab_rollout_decision import ModelWorkloadImage
from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.adapter_lab_rollout_ports import (
    LabRolloutCommandError,
    LabRolloutContext,
    ModelCommandResult,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.failure_lines import (
    failure_summary,
    load_failure_record_settings,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.handlers.handler_lab_rollout_scheduled import (
    HandlerLabRolloutScheduled,
)
from tests.nodes.node_lab_rollout_scheduled_effect.test_golden_chain_lab_rollout_scheduled import (
    SETTINGS,
    T0,
    make_ports,
    tick,
)

pytestmark = pytest.mark.unit

RECORDED = (
    Path(__file__).parent / "fixtures" / "apply_stderr_qdrant_deadline.txt"
).read_text()
NEWER = "20261221T180003Z-98d76d6f"
OLDER = "20261220T131002Z-255124e7"
FATAL = "FATAL: 1 Deployment(s) did not become ready: example-store"
DEADLINE = 'error: deployment "example-store" exceeded its progress deadline'


class _Reader:
    def read(self, key_name: str) -> str | None:
        return "x"


class _Runner:
    def __init__(self, result: ModelCommandResult) -> None:
        self._result = result

    def run(
        self,
        argv: tuple[str, ...],
        *,
        env: Mapping[str, str],
        stdin: str | None = None,
    ) -> ModelCommandResult:
        return self._result


def _command_error(stderr: str, stdout: str = "") -> LabRolloutCommandError:
    ctx = LabRolloutContext(
        _Reader(),
        {},
        _Runner(ModelCommandResult(returncode=1, stderr=stderr, stdout=stdout)),
    )
    with pytest.raises(LabRolloutCommandError) as err:
        ctx.run(("/usr/bin/env", "bash", "apply_lab_lane.sh"))
    return err.value


def _row_detail(exc: Exception) -> str:
    rig = make_ports(
        tags=(NEWER, OLDER),
        images=(ModelWorkloadImage(image="runtime", tag=OLDER),),
        apply_raises=exc,
    )
    HandlerLabRolloutScheduled(ports=rig.ports, settings=SETTINGS).handle(tick(T0))
    return rig.status.rows[0].detail


def test_recorded_sample_row_names_the_fatal_line_not_the_note() -> None:
    detail = _row_detail(_command_error(RECORDED))
    assert "the roll was refused at step apply: LabRolloutCommandError" in detail
    assert FATAL in detail
    assert DEADLINE in detail
    assert "NOTE" not in detail
    assert "delegation rows" not in detail


def test_recorded_sample_command_message_keeps_the_fatal_line_last() -> None:
    message = str(_command_error(RECORDED))
    assert message == f"env exited 1: {DEADLINE} / {FATAL}"


def test_row_detail_is_one_line_without_a_pipe() -> None:
    stderr = "first | piped\nerror: a | b\nFATAL: c | d\n"
    detail = _row_detail(_command_error(stderr))
    assert "\n" not in detail
    assert "|" not in detail
    assert "FATAL: c / d" in detail


def test_the_bounds_are_the_contracts_and_not_literals() -> None:
    block = load_failure_record_settings()
    assert block.max_lines == 3
    many = "\n".join(f"error: line {n}" for n in range(block.max_lines + 4))
    kept = failure_summary(many).split(block.line_separator)
    assert len(kept) == block.max_lines
    assert kept[-1] == f"error: line {block.max_lines + 3}"
    long = "FATAL: " + "x" * (block.max_chars * 2)
    bounded = failure_summary(long)
    assert len(bounded) == block.max_chars
    assert bounded.startswith(block.truncation_mark)


def test_the_node_code_carries_no_failure_bound_literal() -> None:
    source = (
        Path(__file__).parents[3]
        / "src/omnimarket/nodes/node_lab_rollout_scheduled_effect/adapters/failure_lines.py"
    ).read_text()
    block = load_failure_record_settings()
    assert str(block.max_chars) not in source
    assert block.marker_pattern not in source


def test_without_a_marker_line_the_last_lines_are_kept() -> None:
    summary = failure_summary("one\ntwo\nthree\nfour\nfive\n")
    assert summary == "three / four / five"


def test_stdout_is_read_when_stderr_is_empty() -> None:
    message = str(_command_error("", stdout="progress\nFATAL: the apply stopped\n"))
    assert message == "env exited 1: FATAL: the apply stopped"


def test_a_blank_output_names_only_the_exit() -> None:
    assert str(_command_error("  \n\n")) == "env exited 1"


@pytest.mark.parametrize(
    "secret",
    [
        "API_TOKEN=abcd1234efgh5678ijkl",
        "Authorization: Bearer abcdefghijklmnopqrstuvwx0123456789",
        "gh" + "p_0123456789abcdefghijklmnopqrstuvwxyzAB",
        "https://deploy:hunter2hunter2@registry.example/v2/",
        "LAB_K3S_KUBECONFIG_B64=YXBpVmVyc2lvbjogdjEKY2x1c3RlcnM6Ci0gbmFtZTogbGFi",
        '{"clientSecret": "s3cr3t-value-0123456789"}',
    ],
)
def test_secret_shaped_value_never_reaches_the_row(secret: str) -> None:
    # Once on an error line, once on a line the marker does not select (the no-marker tail), once beside the FATAL line.
    for stderr in (
        f"error: apply refused {secret}\nFATAL: did not become ready\n",
        f"setting {secret}\nprogress\n",
        f"{secret}\nFATAL: stopped\n",
    ):
        detail = _row_detail(_command_error(stderr))
        assert "hunter2hunter2" not in detail
        assert "0123456789abcdefghijklmnopqrstuvwxyzAB" not in detail
        assert "abcdefghijklmnopqrstuvwx0123456789" not in detail
        assert "YXBpVmVyc2lvbjogdjEK" not in detail
        assert "abcd1234efgh5678ijkl" not in detail
        assert "s3cr3t-value-0123456789" not in detail
        assert "|" not in detail
