# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The local settings file: its owner-only folder, and the words and checks for damage.

OMN-26620 Amendment 23 (AC118, items 5, 6, f9 and f10). The local credential
adapter is baselined and may only shrink (Canonical File Shape, OMN-20304), so
this behaviour lives here and ``open_local_credentials`` calls it. The adapter
imports this module inside that function, because this module imports the
adapter's error base class.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Final, NoReturn

from omnimarket.handlers.private_files import make_private_dirs
from omnimarket.inference.local_byok_credential_adapter import (
    LocalByokCredentialError,
    local_model_tests_path,
)

__all__: list[str] = [
    "SETTINGS_UNREADABLE_START",
    "LocalSettingsUnreadableError",
    "close_and_raise",
    "is_settings_damage",
    "prepare_settings_file",
    "settings_unreadable_words",
]

#: OMN-26620 AC118: the words a damaged settings file gets, from the onex CLI and
#: the onex TUI alike. The TUI finds the sentence in the CLI's output by this start.
SETTINGS_UNREADABLE_START: Final = "onex could not read its settings file"


def settings_unreadable_words(db_path: Path) -> str:
    """The one sentence for a settings file that cannot be read: what happened,
    what to do and what it costs. Names the file; never SQLite's own words."""
    try:
        shown = "~/" + db_path.relative_to(Path.home()).as_posix()
    except ValueError:
        shown = str(db_path)
    return (
        f"{SETTINGS_UNREADABLE_START} ({shown}). It may be damaged. Move it aside "
        "and run onex setup again; your keys will need to be added again."
    )


class LocalSettingsUnreadableError(LocalByokCredentialError):
    """The local settings database is damaged (truncated or not a database).

    A lock held by another process is not this: that stays SQLite's own
    ``OperationalError`` so a busy file is never called damaged.
    """


def is_settings_damage(error: sqlite3.DatabaseError) -> bool:
    """Whether SQLite's error means the file is damaged, not merely busy."""
    said = str(error).lower()
    return type(error) is sqlite3.DatabaseError or any(
        word in said for word in ("malformed", "not a database")
    )


def _zero_byte_file_lost_keys(db_path: Path) -> bool:
    """Whether a file with no bytes once held keys: the saved model tests name one."""
    try:
        saved = json.loads(local_model_tests_path(db_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return bool(saved)


def prepare_settings_file(db_path: Path) -> None:
    """Make the settings folder and file owner-only; refuse a file that lost its keys.

    Fixer f10, item 5: ``~/.omninode/delegation`` is 0700. Items 6 and f9: a
    file with no bytes is what sqlite and ``touch`` leave for a moment before
    the tables are written, so on its own it is "no providers yet". It is
    damage only when something beside it shows keys were stored (the saved
    model tests), because then the contents were lost and reading it as empty
    would hide the lost keys.
    """
    make_private_dirs(db_path.parent)
    if (
        db_path.exists()
        and db_path.stat().st_size == 0
        and _zero_byte_file_lost_keys(db_path)
    ):
        raise LocalSettingsUnreadableError(settings_unreadable_words(db_path))
    # OMN-18695 (moved from open_local_credentials): make the file owner-only BEFORE a value can be written into
    # it. ``touch(mode=0o600)`` then ``chmod``, rather than tightening after
    # the write: letting sqlite create it at the umask default leaves a window
    # in which a credential is on disk at 0644. This database is shared with
    # the delegation evidence rows, which the projection path may have created
    # already -- tightening an existing file is the point, not a side effect.
    db_path.touch(mode=0o600, exist_ok=True)
    db_path.chmod(0o600)


def close_and_raise(
    conn: sqlite3.Connection, error: BaseException, db_path: Path
) -> NoReturn:
    """Close a connection whose setup failed, then raise.

    OMN-17427: closing first means the traceback cannot retain a write lock.
    AC118: damage is raised as the plain settings error; anything else, a busy
    file included, is raised as itself.
    """
    conn.close()
    if isinstance(error, sqlite3.DatabaseError) and is_settings_damage(error):
        raise LocalSettingsUnreadableError(
            settings_unreadable_words(db_path)
        ) from error
    raise error
