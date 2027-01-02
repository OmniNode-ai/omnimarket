# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One shipped source file read at the boundary, repo-relative path and text."""

from pydantic import BaseModel, ConfigDict, Field

#: Source folders that only serve tests, at any depth: the tests and the support code of them.
TEST_SUPPORT_FOLDERS = frozenset({"tests", "testing"})


class ModelSourceModule(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    path: str = Field(min_length=1, description="Repo-relative path.")
    text: str = Field(description="File text.")
