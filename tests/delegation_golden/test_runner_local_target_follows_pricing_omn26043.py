# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The probe calls a model local when the cost contract declares it on an owned GPU (OMN-26043).

Run 46238593201 (dev nightly, 2026-11-29, gating leg) failed cases I1, I3 and I7
with ``tier_behavior: expected free_local_first, delegated_to='Inkling-2-Mini'``
although each row ended ``completed`` with cost 0.0 and the quality gate passed.
The probe told a local target apart by a short list of name fragments that did
not contain Inkling, which the cost contract declares under provider ``local``
(OMN-25856). The local test now also reads the contract's owned-GPU rows.
"""

from __future__ import annotations

import pytest

from tests.delegation_golden import runner as runner_module


@pytest.mark.parametrize(
    "target",
    ["Inkling-2-Mini", "Qwen3.8-27B", "DeepSeek-R1-14B", "Qwen3-Coder-30B"],
)
def test_owned_gpu_models_are_local(target: str) -> None:
    assert runner_module._is_local_target(target) is True


@pytest.mark.parametrize(
    "target",
    [
        "nvidia/nemotron-3.5-super-vl:free",
        "claude-sonnet-5-5",
        "gemini-2.5-flash",
        "Inkling-9-Nonexistent",
        None,
        "",
    ],
)
def test_positive_control_cloud_and_unlisted_models_are_not_local(
    target: str | None,
) -> None:
    assert runner_module._is_local_target(target) is False
