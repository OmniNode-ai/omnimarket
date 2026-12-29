# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The start of the container listing and of the mount inspection, shared by the mount port and the list-only read."""

from typing import Final

CONTAINER_LIST_ARGV: Final = ("docker", "ps")
CONTAINER_INSPECT_ARGV: Final = ("docker", "inspect", "--format")
