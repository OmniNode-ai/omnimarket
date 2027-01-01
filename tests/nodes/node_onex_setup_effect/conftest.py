# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""No test of this folder starts or changes the shipped stack or Docker (OMN-26620)."""

from tests.shipped_stack_guard import shipped_stack_guard

__all__ = ["shipped_stack_guard"]
