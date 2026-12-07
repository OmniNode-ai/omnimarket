# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The `onex doctor` row for the last delegation change (OMN-26620).

A failed `onex delegation on|off` says "Run onex doctor to see why" and keeps
its real cause in ~/.onex/logs/delegation.log. This row reads the end of that
log and says the last failure as one plain sentence, with its fix when onex
knows one. The cause itself is never shown: it can name internals, and it is
for support.
"""

from __future__ import annotations

import os
import re
import stat
from datetime import datetime
from typing import ClassVar

from omnibase_core.doctor.doctor_check_base import DoctorCheckBase
from omnibase_core.enums.enum_doctor_category import EnumDoctorCategory
from omnibase_core.enums.enum_health_status_value import EnumHealthStatusValue
from omnibase_core.models.doctor.model_doctor_check_result import (
    ModelDoctorCheckResult,
)

from omnimarket.nodes.node_onex_setup_effect.cli_delegation import diagnostics_log
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
    tui_design,
)

#: How much of the log's end is read: its lines are cut to 400 characters.
_TAIL_BYTES = 64 * 1024
#: One line the delegation switch writes.
_LINE = re.compile(
    r"^(?P<when>\S+) delegation (?P<state>on|off) (?P<how>failed|worked)\b"
)
#: A cause onex knows, and the word of its fix (tui_design.yaml words).
_KNOWN = (
    (re.compile(r"ONEX_HOOKS_MASK"), "doctor_deleg_fix_shell_{state}"),
    (
        re.compile(r"PermissionError|Permission denied|Read-only file system"),
        "doctor_deleg_fix_write",
    ),
    (
        re.compile(r"FileNotFoundError.*\bclaude\b|claude: (?:command )?not found"),
        "doctor_deleg_fix_claude",
    ),
    (re.compile(r"TimeoutExpired|timed out"), "doctor_deleg_fix_slow"),
)


def _word(key: str, **values: str) -> str:
    return tui_design().words[key].format(**values)


def _last_lines() -> list[str]:
    """The whole lines at the end of the log, none when there is no log;
    raises OSError when it cannot be read (a folder, a link, no permission)."""
    path = diagnostics_log()
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return []
    with os.fdopen(fd, "rb") as log:
        size = os.fstat(log.fileno())
        if not stat.S_ISREG(size.st_mode):
            raise IsADirectoryError(str(path))
        start = max(0, size.st_size - _TAIL_BYTES)
        log.seek(start)
        lines = log.read(_TAIL_BYTES).decode("utf-8", errors="replace").splitlines()
    # The first line read may be cut by where the read started.
    return lines[1:] if start else lines


def _fix(cause: str, state: str) -> str:
    for pattern, key in _KNOWN:
        if pattern.search(cause):
            return _word(key.format(state=state), state=state)
    return _word("doctor_deleg_fix_again", state=state)


class CheckDelegationLog(DoctorCheckBase):
    """Why the last delegation change failed; reads nothing that could change."""

    check_id: ClassVar[str] = "delegation"
    check_name: ClassVar[str] = "Last delegation change"
    category: ClassVar[EnumDoctorCategory] = EnumDoctorCategory.SERVICES

    def run(self) -> ModelDoctorCheckResult:
        try:
            lines = _last_lines()
        except OSError:
            return self._result(
                EnumHealthStatusValue.UNKNOWN, _word("doctor_deleg_unreadable")
            )
        for line in reversed(lines):
            found = _LINE.match(line)
            if found is None:
                continue
            try:
                day = datetime.fromisoformat(found["when"]).date().isoformat()
            except ValueError:
                continue
            state = found["state"]
            if found["how"] == "worked":
                return self._result(
                    EnumHealthStatusValue.HEALTHY, _word("doctor_deleg_worked")
                )
            cause = line[found.end() :]
            # The marker the Doctor page splits a row's fix at (doctor_page.fix_marker).
            marker = str(getattr(tui_design().doctor_page, "fix_marker", ""))
            said = _word("doctor_deleg_failed", state=state, day=day)
            return self._result(
                EnumHealthStatusValue.DEGRADED,
                f"{said} {marker} {_fix(cause, state)}",
            )
        return self._result(EnumHealthStatusValue.HEALTHY, _word("doctor_deleg_none"))

    def _result(
        self, status: EnumHealthStatusValue, message: str
    ) -> ModelDoctorCheckResult:
        return ModelDoctorCheckResult(
            name=self.check_name, category=self.category, status=status, message=message
        )
