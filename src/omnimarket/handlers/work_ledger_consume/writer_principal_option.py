# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ``--writer-principal`` option's callback: split each value on commas and whitespace."""

from __future__ import annotations

import re

import click


def split_writer_principals(
    ctx: click.Context, param: click.Parameter, values: tuple[str, ...]
) -> tuple[str, ...]:
    return tuple(
        name for value in values for name in re.split(r"[,\s]+", value) if name
    )
