# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The production ProtocolLedgerRowsReader: the ledger reader module, run as a subprocess (OMN-20547).

The interpreter is the first executable file among ``ONEX_LEDGER_READER_PYTHON``, the first word of
``ONEX_LEDGER_BUS_APPEND_COMMAND`` and ``$OMNI_HOME/.onex-dispatch-venv/bin/python``; a missing or non-executable
candidate is skipped, and none usable is a ``LedgerReadError`` naming each. The reader module answers from the bus-fed projection and prints one row per
line; exit 0 is a fresh answer, exit 1 a stale one (printed, and the reader's own line is kept on stderr),
every other exit (3 not-moved, 69 unreadable, and an exit 1 whose stderr carries no ``status=stale`` reader line, such as an
interpreter that cannot import the module) is a ``LedgerReadError``. No ledger file is opened.
"""

from __future__ import annotations

import os
import shlex
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from omnimarket.protocols.protocol_ledger_rows_reader import LedgerReadError

__all__ = ["READER_MODULE", "SubprocessLedgerRowsReader"]

READER_MODULE = "omnimarket.nodes.node_work_ledger_reader_effect"
INTERPRETER_ENV = "ONEX_LEDGER_BUS_APPEND_COMMAND"
READER_PYTHON_ENV = "ONEX_LEDGER_READER_PYTHON"
DISPATCH_VENV_PYTHON = ".onex-dispatch-venv/bin/python"
_STALE = "status=stale"


def _usable(source: str, path: str, skipped: list[str]) -> bool:
    """True when ``path`` is an executable file; otherwise the reason it is skipped is appended."""
    candidate = Path(path)
    if not candidate.is_file():
        skipped.append(f"{source} {path} is not a file")
        return False
    if not os.access(candidate, os.X_OK):
        skipped.append(f"{source} {path} is not executable")
        return False
    return True


class SubprocessLedgerRowsReader:
    """Runs ``<interpreter> -m <reader module> --reader NAME --query rows ...`` and returns the rows."""

    def __init__(
        self,
        environ: Mapping[str, str],
        *,
        timeout_seconds: float = 120.0,
        run: Callable[..., Any] = subprocess.run,
    ) -> None:
        self._environ = environ
        self._timeout = timeout_seconds
        self._run = run

    @classmethod
    def from_process_environment(
        cls, *, timeout_seconds: float
    ) -> SubprocessLedgerRowsReader:
        """A reader that runs under this process's environment and waits at most ``timeout_seconds`` for each answer."""
        return cls(os.environ, timeout_seconds=timeout_seconds)

    def _interpreter(self) -> str:
        """The first candidate that is an executable file; when none is, every skipped one is named."""
        skipped: list[str] = []
        override = self._environ.get(READER_PYTHON_ENV, "").strip()
        if not override:
            skipped.append(f"{READER_PYTHON_ENV} is not set")
        elif _usable(READER_PYTHON_ENV, override, skipped):
            return override
        raw = self._environ.get(INTERPRETER_ENV, "").strip()
        try:
            words = shlex.split(raw)
        except ValueError as exc:
            words = []
            skipped.append(f"{INTERPRETER_ENV} does not split into a command ({exc})")
        else:
            if not words:
                skipped.append(f"{INTERPRETER_ENV} is not set")
        if words and _usable(INTERPRETER_ENV, words[0], skipped):
            return words[0]
        home = self._environ.get("OMNI_HOME", "").strip()
        label = f"$OMNI_HOME/{DISPATCH_VENV_PYTHON}"
        if not home:
            skipped.append(f"{label}: OMNI_HOME is not set")
        else:
            venv_python = str(Path(home) / DISPATCH_VENV_PYTHON)
            if _usable(DISPATCH_VENV_PYTHON, venv_python, skipped):
                return venv_python
        raise LedgerReadError(
            "no usable ledger reader interpreter; skipped: " + "; ".join(skipped)
        )

    def rows(
        self,
        *,
        reader: str,
        window_hours: int,
        kinds: Sequence[str] = (),
        lanes: Sequence[str] = (),
    ) -> tuple[str, ...]:
        argv = self._argv(reader, "rows", window_hours)
        for kind in kinds:
            argv += ["--kind", kind]
        for lane in lanes:
            argv += ["--row-lane", lane]
        return self._answer(argv, reader)

    def open_claims(self, *, reader: str, window_hours: int) -> tuple[str, ...]:
        """The query node's ``open-claims`` answer for claims made in the window: its heading line, then one ``OPEN-CLAIM`` line per open claim.

        One point query on the projection's open set (``work_ledger_state``), never a fold over rows. A refused or unreadable
        answer is a ``LedgerReadError``, so no caller reads "no open claims" from a ledger that did not answer.
        """
        return self._answer(self._argv(reader, "open-claims", window_hours), reader)

    def _argv(self, reader: str, query: str, window_hours: int) -> list[str]:
        return [
            self._interpreter(),
            "-m",
            READER_MODULE,
            "--reader",
            reader,
            "--query",
            query,
            "--window-hours",
            str(window_hours),
        ]

    def _answer(self, argv: list[str], reader: str) -> tuple[str, ...]:
        try:
            done = self._run(
                argv,
                capture_output=True,
                text=True,
                timeout=self._timeout,
                check=False,
                env=dict(self._environ),
            )
        except subprocess.TimeoutExpired as exc:
            raise LedgerReadError(
                f"reader {reader} timed out after {self._timeout:g}s"
            ) from exc
        except OSError as exc:
            raise LedgerReadError(
                f"reader {reader} could not run ({type(exc).__name__})"
            ) from exc
        stderr = str(done.stderr or "")
        stale = done.returncode == 1 and _STALE in stderr
        if done.returncode != 0 and not stale:
            tail = " ".join(stderr.split())[-200:]
            raise LedgerReadError(f"reader {reader} exited {done.returncode}: {tail}")
        if stale:
            sys.stderr.write(stderr)
        return tuple(line for line in str(done.stdout).splitlines() if line.strip())
