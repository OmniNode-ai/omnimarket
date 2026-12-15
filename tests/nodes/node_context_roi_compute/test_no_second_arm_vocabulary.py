# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Guard: no second arm vocabulary exists outside the canonical factor matrix.

Ensures that:
1. No rogue ``node_code_eval_context_arm_compute`` directory exists.
2. Every arm produced by the two builder functions uses ``EnumArmLabel``
   and ``EnumContextFactor`` members exclusively.
3. The ``off`` arm carries zero factors.
4. ``ModelFactorArm`` rejects an invalid label string via Pydantic validation.
"""

from __future__ import annotations

from pathlib import Path

import omnibase_core.enums.enum_context_factor as factor_enum_mod
import pytest
from pydantic import ValidationError

import omnimarket.models.model_factor_arm as arm_mod
import omnimarket.models.model_factor_matrix as matrix_mod
import omnimarket.nodes


def test_no_second_arm_vocabulary_directory() -> None:
    """The nodes directory must not contain a rogue arm-compute node."""
    nodes_dir = Path(omnimarket.nodes.__file__).parent
    rogue = nodes_dir / "node_code_eval_context_arm_compute"
    assert not rogue.exists(), (
        f"Unexpected directory {rogue} found — arm vocabulary must live "
        "only in the canonical factor matrix."
    )


def test_all_arms_use_canonical_enums() -> None:
    """Every arm from both builders has an EnumArmLabel and EnumContextFactor factors."""
    valid_labels = set(arm_mod.EnumArmLabel)
    valid_factors = set(factor_enum_mod.EnumContextFactor)

    all_arms = (
        matrix_mod.build_canonical_factor_matrix()
        + matrix_mod.build_code_eval_context_arms()
    )

    for arm in all_arms:
        assert arm.label in valid_labels, (
            f"Arm label {arm.label!r} is not a member of EnumArmLabel."
        )
        for factor in arm.factors:
            assert factor in valid_factors, (
                f"Factor {factor!r} on arm {arm.label!r} is not a member of EnumContextFactor."
            )


def test_off_arm_has_no_factors() -> None:
    """The 'off' arm is the baseline and must carry zero factors."""
    all_arms = (
        matrix_mod.build_canonical_factor_matrix()
        + matrix_mod.build_code_eval_context_arms()
    )
    off_arms = [arm for arm in all_arms if arm.label == arm_mod.EnumArmLabel.OFF]
    assert off_arms, "No 'off' arm found in the matrix."
    for arm in off_arms:
        assert len(arm.factors) == 0, (
            f"'off' arm has {len(arm.factors)} factor(s); expected 0."
        )


def test_model_factor_arm_rejects_bogus_label() -> None:
    """ModelFactorArm(label='bogus') must raise pydantic.ValidationError."""
    with pytest.raises(ValidationError):
        arm_mod.ModelFactorArm(label="bogus")
