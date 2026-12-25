# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The production ProtocolLedgerRowsReader: the ledger reader module, run as a subprocess (OMN-20547).

The interpreter is the first executable file among ``ONEX_LEDGER_READER_PYTHON``, the first word of
``ONEX_LEDGER_BUS_READ_COMMAND``, the first word of ``ONEX_LEDGER_BUS_APPEND_COMMAND`` and
``$OMNI_HOME/.onex-dispatch-venv/bin/python``; a missing or non-executable candidate is skipped, and none usable is a
``LedgerReadError`` naming each. The reader module answers from the bus-fed projection and prints one row per
line; exit 0 is a fresh answer, exit 1 a stale one (printed, and the reader's own line is kept on stderr),
every other exit (3 not-moved, 69 unreadable, and an exit 1 whose stderr carries no ``status=stale`` reader line, such as an
interpreter that cannot import the module) is a ``LedgerReadError``. No ledger file is opened.
"""

from __future__ import annotations

import os
import shlex
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from omnimarket.protocols.protocol_ledger_rows_reader import LedgerReadError

__all__ = ["READER_MODULE", "SubprocessLedgerRowsReader", "read_time_limit"]

_LIMIT_SECONDS: ContextVar[float | None] = ContextVar(
    "ledger_read_limit_seconds", default=None
)


@contextmanager
def read_time_limit(seconds: float) -> Iterator[None]:
    """Give up a read made inside this block after ``seconds``, when that is under the reader's own limit (OMN-27481)."""
    token = _LIMIT_SECONDS.set(seconds)
    try:
        yield
    finally:
        _LIMIT_SECONDS.reset(token)


READER_MODULE = "omnimarket.nodes.node_work_ledger_reader_effect"
READ_COMMAND_ENV = "ONEX_LEDGER_BUS_READ_COMMAND"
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
    """Runs ``<interpreter> -m <reader module> --reader NAME --query rows|open-claims ...`` and returns the answer's lines."""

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

    def _interpreter(self) -> str:
        """The first candidate that is an executable file; when none is, every skipped one is named."""
        skipped: list[str] = []
        override = self._environ.get(READER_PYTHON_ENV, "").strip()
        if not override:
            skipped.append(f"{READER_PYTHON_ENV} is not set")
        elif _usable(READER_PYTHON_ENV, override, skipped):
            return override
        for name in (READ_COMMAND_ENV, INTERPRETER_ENV):
            raw = self._environ.get(name, "").strip()
            try:
                words = shlex.split(raw)
            except ValueError as exc:
                skipped.append(f"{name} does not split into a command ({exc})")
                continue
            if not words:
                skipped.append(f"{name} is not set")
            elif _usable(name, words[0], skipped):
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
        ticket: str = "",
        term: str = "",
    ) -> tuple[str, ...]:
        argv = self._argv(reader, "rows", window_hours)
        if ticket:
            argv += ["--ticket", ticket]
        if term:
            argv += ["--term", term]
        for kind in kinds:
            argv += ["--kind", kind]
        for lane in lanes:
            argv += ["--row-lane", lane]
        return self._answer(reader, argv)

    def repo_rows(
        self, *, reader: str, repo: str, window_hours: int
    ) -> tuple[str, ...]:
        """The ``repo-rows`` point query, taken to a file so no stdout bound cuts it (OMN-20548).

        A stale answer is refused: it can lack the newest HOLD.
        """
        with tempfile.TemporaryDirectory() as scratch:
            out = Path(scratch) / "repo-rows.txt"
            argv = self._argv(reader, "repo-rows", window_hours)
            argv += ["--repo", repo, "--out", str(out)]
            self._answer(reader, argv, stale_ok=False)
            try:
                text = out.read_text(encoding="utf-8")
            except OSError as exc:
                raise LedgerReadError(
                    f"reader {reader} wrote no rows file ({type(exc).__name__})"
                ) from exc
        return tuple(line for line in text.splitlines() if line.strip())

    def open_claims(self, *, reader: str, window_hours: int) -> tuple[str, ...]:
        """The point query ``open-claims`` of the window: one small answer from the state table, never the window queue."""
        return self._answer(reader, self._argv(reader, "open-claims", window_hours))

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

    def _answer(
        self, reader: str, argv: list[str], *, stale_ok: bool = True
    ) -> tuple[str, ...]:
        limit = _LIMIT_SECONDS.get()
        timeout = self._timeout if limit is None else min(self._timeout, limit)
        try:
            done = self._run(
                argv,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
                env=dict(self._environ),
            )
        except subprocess.TimeoutExpired as exc:
            raise LedgerReadError(
                f"reader {reader} timed out after {timeout:g}s"
            ) from exc
        except OSError as exc:
            raise LedgerReadError(
                f"reader {reader} could not run ({type(exc).__name__})"
            ) from exc
        stderr = str(done.stderr or "")
        stale = stale_ok and done.returncode == 1 and _STALE in stderr
        if done.returncode != 0 and not stale:
            tail = " ".join(stderr.split())[-200:]
            raise LedgerReadError(f"reader {reader} exited {done.returncode}: {tail}")
        if stale:
            sys.stderr.write(stderr)
        return tuple(line for line in str(done.stdout).splitlines() if line.strip())
