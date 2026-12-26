# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Readers for node_lab_alarm's k3s-datastore condition (OMN-28167): the server's journal and the database file size."""

from __future__ import annotations

import shlex
import subprocess
from collections.abc import Sequence
from pathlib import Path

from omnimarket.nodes.node_lab_alarm.protocols import K3sDatastoreUnreadableError

__all__ = ["InMemoryK3sDatastoreReader", "SshK3sDatastoreReader"]

#: The lines of the server's compaction that this condition reads: k3s on SQLite, and k3s on its own etcd.
#: Filtered on the server host, so no other line of the journal (a slow statement carries its arguments) is ever read.
_COMPACTION_LINES = "COMPACT compacted from|COMPACT deleted|Compact failed|finished scheduled compaction"


class InMemoryK3sDatastoreReader:
    """Serves a recorded journal and size; a None side refuses to be read."""

    def __init__(
        self,
        journal: str | None = "",
        size: int | None = 0,
        unit_logged: bool = True,
    ) -> None:
        self.journal = journal
        self.size = size
        self.logged = unit_logged

    def read_compaction_journal(self, window_seconds: float, timeout: float) -> str:
        if self.journal is None:
            raise K3sDatastoreUnreadableError("journal fixture is unreadable")
        return self.journal

    def unit_logged(self, window_seconds: float, timeout: float) -> bool:
        return self.logged

    def read_database_bytes(self, timeout: float) -> int:
        if self.size is None:
            raise K3sDatastoreUnreadableError("size fixture is unreadable")
        return self.size


class SshK3sDatastoreReader:
    """``journalctl`` and ``stat`` through the overlay's argv prefix, read only.

    The prefix reaches a shell on the cluster's server host and carries whatever right reads the database folder
    (ssh and its own sudo). Behind ssh the arguments are shell-quoted, because ssh hands the joined text to a
    remote shell; any other prefix takes them as they are. A command that fails or does not answer raises
    ``K3sDatastoreUnreadableError``; nothing here returns a value it did not read.
    """

    def __init__(
        self, host_command: Sequence[str], unit: str, database_path: str
    ) -> None:
        self._prefix = list(host_command)
        self._unit = unit
        self._database_path = database_path

    def _argv(self, args: Sequence[str]) -> list[str]:
        if Path(self._prefix[0]).name != "ssh":
            return [*self._prefix, *args]
        return [*self._prefix, *(shlex.quote(part) for part in args)]

    def _run(
        self, args: Sequence[str], timeout: float
    ) -> subprocess.CompletedProcess[str]:
        try:
            return subprocess.run(
                self._argv(args),
                capture_output=True,
                text=True,
                check=False,
                timeout=timeout,
            )
        except (subprocess.TimeoutExpired, OSError) as exc:
            raise K3sDatastoreUnreadableError(
                f"{args[0]} failed: {type(exc).__name__}"
            ) from None

    @staticmethod
    def _refusal(
        command: str, result: subprocess.CompletedProcess[str]
    ) -> K3sDatastoreUnreadableError:
        return K3sDatastoreUnreadableError(
            f"{command} exited {result.returncode}: {(result.stderr or '').strip()[:200]}"
        )

    def _journal(self, window_seconds: float, extra: Sequence[str]) -> list[str]:
        return [
            "journalctl",
            "-u",
            self._unit,
            f"--since=-{int(window_seconds)}s",
            "--quiet",
            "--no-pager",
            *extra,
        ]

    def read_compaction_journal(self, window_seconds: float, timeout: float) -> str:
        result = self._run(
            self._journal(
                window_seconds, ["--output=cat", f"--grep={_COMPACTION_LINES}"]
            ),
            timeout,
        )
        # journalctl exits 1 with nothing on either stream when no line matches the pattern.
        silent = not (result.stdout or "").strip() and not (result.stderr or "").strip()
        if result.returncode != 0 and not (result.returncode == 1 and silent):
            raise self._refusal("journalctl", result)
        return result.stdout or ""

    def unit_logged(self, window_seconds: float, timeout: float) -> bool:
        """Whether the unit wrote anything at all in the window; only the entry's priority is asked for."""
        result = self._run(
            self._journal(
                window_seconds,
                ["--lines=1", "--output=json", "--output-fields=PRIORITY"],
            ),
            timeout,
        )
        if result.returncode != 0:
            raise self._refusal("journalctl", result)
        return bool((result.stdout or "").strip())

    def read_database_bytes(self, timeout: float) -> int:
        result = self._run(["stat", "-c", "%s", self._database_path], timeout)
        if result.returncode != 0:
            raise self._refusal("stat", result)
        text = (result.stdout or "").strip()
        if not text.isdigit():
            raise K3sDatastoreUnreadableError(
                "stat printed no byte count for the database file"
            )
        return int(text)
