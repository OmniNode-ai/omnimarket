# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The order pytest collects the files in, and the order the tests start in."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelTestOrderResult(BaseModel):
    """``item_order`` holds indices into the request's ``item_files``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    collection_files: tuple[str, ...]
    item_order: tuple[int, ...]
