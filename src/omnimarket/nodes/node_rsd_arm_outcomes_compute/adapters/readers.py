# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The reads the command makes for the handler: the contract's config block, a file's text, standard input (OMN-28005)."""

from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path

from omnimarket.nodes.contract_topics import contract_section
from omnimarket.nodes.node_rsd_arm_outcomes_compute.models.model_rsd_arm_outcomes import (
    ModelRsdArmOutcomesConfig,
)


def load_rsd_arm_outcomes_config(path: Path) -> ModelRsdArmOutcomesConfig:
    """Read ``config.rsd_arm`` of a contract; fail closed when it is absent."""
    return ModelRsdArmOutcomesConfig.model_validate(
        contract_section(path, "config", "rsd_arm")
    )


def read_file(path: Path, load: Callable[[Path], str] = Path.read_text) -> str:
    return load(path)


def read_lines(path: Path, load: Callable[..., str] = Path.read_text) -> list[str]:
    """The lines of a ledger file; a byte that is not UTF-8 reads as a replacement character, never ends the read of a file of ninety thousand rows."""
    return load(path, encoding="utf-8", errors="replace").splitlines()


def read_stdin() -> str:
    return sys.stdin.read()
