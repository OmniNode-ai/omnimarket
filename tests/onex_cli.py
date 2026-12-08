# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""How a test runs the onex command.

omnibase-core stopped declaring the ``onex`` launcher (OMN-25070, omnibase_core#2354), so no
``bin/onex`` exists beside the test interpreter. The CLI is the module the omninode-onex launcher
names, run by the interpreter the test already uses.
"""

from __future__ import annotations

import sys

ONEX_MODULE = "omnibase_core.cli.cli_commands"
ONEX_ARGV: list[str] = [sys.executable, "-m", ONEX_MODULE]
