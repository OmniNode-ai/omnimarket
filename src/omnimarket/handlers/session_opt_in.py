# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Whether a session opted in to session start (OMN-21149, operator ruling).

Session start is optional and manual: the session-start skill writes the session's id to the
shared marker directory, or the session was launched with ONEX_SESSION_OPTIN=1;
ONEX_SESSION_OPTIN=0 keeps it out. The default is out. The hook adapter's SessionStart recovery
route reads it here (OMN-27486). The operator-access-mode hook keeps its own copy, because it is
installed as a standard-library-only tree; a test holds the two to the same answers.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from pathlib import Path

OPTIN_DIR_ENV = "ONEX_SESSION_OPTIN_DIR"
OPTIN_ENV = "ONEX_SESSION_OPTIN"
OPTIN_TOKEN = re.compile(r"^[A-Za-z0-9._-]+$")


def session_opted_in(session_id: str, environ: Mapping[str, str] | None = None) -> bool:
    """True when the launch environment or the session's marker file opts the session in."""
    environ = os.environ if environ is None else environ
    decided = environ.get(OPTIN_ENV, "").strip().lower()
    if decided in {"1", "on", "true"}:
        return True
    if decided in {"0", "off", "false"}:
        return False
    if not OPTIN_TOKEN.match(session_id):
        return False
    override = environ.get(OPTIN_DIR_ENV, "").strip()
    home = environ.get("HOME", "").strip()
    if override:
        directory = Path(override)
    elif home:
        directory = Path(home) / ".local" / "state" / "onex" / "session-opt-in"
    else:
        return False
    return (directory / session_id).is_file()


__all__ = ["OPTIN_DIR_ENV", "OPTIN_ENV", "OPTIN_TOKEN", "session_opted_in"]
