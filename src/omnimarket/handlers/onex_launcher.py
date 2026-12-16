# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The argv prefix that runs the onex command under the current interpreter.

omnibase-core stopped declaring the ``onex`` launcher (OMN-25070, omnibase_core#2354); the
omninode-onex package declares it. An install that carries omninode-onex has the launcher beside the
interpreter. An environment without it runs the module the launcher names.
"""

from __future__ import annotations

import sys
from pathlib import Path

ONEX_MODULE = "omnibase_core.cli.cli_commands"

#: ``python -m`` on a module its own package already imported prints a runpy
#: RuntimeWarning on stderr. Callers read stdout and stderr as one stream, so that
#: line lands in the JSON the command prints and fails its validation.
_QUIET_RUNPY = f"ignore:'{ONEX_MODULE}' found in sys.modules:RuntimeWarning"


def onex_argv() -> list[str]:
    """The launcher beside this interpreter when it exists, else the module the launcher names."""
    beside = Path(sys.executable).parent / "onex"
    if beside.is_file():
        return [str(beside)]
    return [sys.executable, "-W", _QUIET_RUNPY, "-m", ONEX_MODULE]
