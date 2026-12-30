# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The declared budget of an integration-proof check (OMN-26725).

An integration proof is an ``onex lab-work run`` command: it places a unit on a
lab host and waits for its receipt, so it outlasts the per-check ceiling that
bounds a plain command (300 s on the dev runtime). The ceiling stays global and
unchanged; the proof declares its own wait with the command's ``--timeout`` and
the collector reads that declaration as the item's budget.

The budget is capped below the dispatch deadline and the open dispatch budget
still clamps it, so a declared value never lets one check outrun a dispatch.
"""

from __future__ import annotations

import re
from typing import Final

# ``onex lab-work run`` waits this long when ``--timeout`` is not given.
LAB_WORK_DEFAULT_TIMEOUT_S: Final[int] = 1800

# Time past the declared wait for the receipt readback and the process exit.
_MARGIN_S: Final[float] = 30.0

# No declared budget exceeds this; it equals the lock-exact build ceiling and
# sits above the 600 s dispatch deadline only for a run with no open budget
# (the local Done gate), which is the one place a lab proof is executed.
INTEGRATION_PROOF_CAP_S: Final[float] = 900.0

# ``onex lab-work run`` in command position: first word, or after a separator,
# optionally behind ``env`` and VAR=value words. The project-installed CLI can also
# be launched with ``uv run`` or ``uv run --frozen``. Prose that merely mentions the
# words (``echo onex lab-work run``) does not declare a budget. A wrapper path may be
# quoted (``"${OMNI_HOME:?}/.../onex" lab-work run``, OMN-26709). OMN-26451: where no
# ``onex`` script is installed the head is read as ``python -m <command line module>``.
_ONEX: Final[str] = r"(?:\S*/)?onex[\x22\x27]?"
_MODULE_FORM: Final[str] = (
    r"(?:'[^']*/|\S*/)?python[\d.]*'?\s+-m\s+omnibase_core\.cli\.cli_commands"
)
_LAB_RUN = re.compile(
    r"(?:^|[;&|(])\s*(?:env\s+)?(?:\w+=\S*\s+)*"
    r"(?:uv\s+run\s+(?:--frozen\s+)?)?"
    rf"(?:{_ONEX}|{_MODULE_FORM})\s+lab-work\s+run(?=\s)"
)
_TIMEOUT = re.compile(r"(?:^|\s)--timeout(?:=|\s+)(\d+)(?=\s|$)")


def integration_proof_ceiling_s(command: str) -> float | None:
    """The ceiling an ``onex lab-work run`` command declares, or None for any other."""
    if _LAB_RUN.search(command) is None:
        return None
    declared = _TIMEOUT.search(command)
    wait = float(declared.group(1)) if declared else float(LAB_WORK_DEFAULT_TIMEOUT_S)
    return min(wait + _MARGIN_S, INTEGRATION_PROOF_CAP_S)


__all__ = [
    "INTEGRATION_PROOF_CAP_S",
    "LAB_WORK_DEFAULT_TIMEOUT_S",
    "integration_proof_ceiling_s",
]
