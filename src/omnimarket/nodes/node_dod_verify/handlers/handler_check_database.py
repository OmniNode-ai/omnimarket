# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Decide how a check that asks for a Postgres runs on its host (OMN-28680).

A check asks when a file it names reads the password variable the hosted evidence
job sets beside its Postgres service. The host offers, in order: a named database
that answers, or a throwaway cluster started from its own server programs and
removed after the check. A host that offers neither does not run the check, so it
is not a finding about the product. This handler only writes the shell that does
that; the collector's command runner runs it, inside the check's time limit and
process group.

The script ends with ``DATABASE_NOT_RUN_EXIT`` only when it did not run the
command: a command's own exit with that number is turned into 1, so a check cannot
put itself into the not-run record.
"""

from __future__ import annotations

import re
import shlex

from omnimarket.nodes.node_dod_verify.models.model_check_database import (
    ModelCheckDatabaseRequest,
    ModelCheckDatabaseResult,
)

__all__ = [
    "DATABASE_NOT_AVAILABLE_MARKER",
    "DATABASE_NOT_RUN_EXIT",
    "HandlerCheckDatabase",
]

DATABASE_NOT_AVAILABLE_MARKER = "DATABASE_NOT_AVAILABLE:"
DATABASE_NOT_RUN_EXIT = 96
# A word the shell may expand a variable in, with nothing that could run.
_PLAIN_WORD = re.compile(r"[A-Za-z0-9_./${}~+-]+")

_SCRIPT = """\
db_not_run() { echo "@MARKER@ $1, so this check was not run."; exit @EXIT@; }
db_run() {
  bash -o pipefail -c @COMMAND@
  db_status=$?
  [ "$db_status" -ne @EXIT@ ] || db_status=1
  return "$db_status"
}
if ! grep -qsF -- @P@PASSWORD @FILES@; then
  db_run
  exit
fi
if [ -n "${@P@PASSWORD:-}" ] && (exec 3<>"/dev/tcp/${@P@HOST:-localhost}/${@P@PORT:-5432}") 2>/dev/null; then
  db_run
  exit
fi
db_initdb=$(command -v initdb) && db_pg_ctl=$(command -v pg_ctl) || db_pg_ctl=""
for db_dir in @DIRECTORIES@; do
  [ -n "$db_pg_ctl" ] && break
  [ -x "$db_dir/initdb" ] && [ -x "$db_dir/pg_ctl" ] &&
    db_initdb=$db_dir/initdb db_pg_ctl=$db_dir/pg_ctl
done
[ -n "$db_pg_ctl" ] ||
  db_not_run "no database answers and this host has no initdb and pg_ctl"
db_dir=$(mktemp -d) || db_not_run "no scratch folder for a throwaway database"
db_stop() {
  "$db_pg_ctl" -D "$db_dir/data" -m immediate -w stop >/dev/null 2>&1
  rm -rf "$db_dir"
}
trap db_stop EXIT
# pg_ctl detaches the server, so a watcher in a session of its own stops it if a
# time limit kills this shell before the trap can.
if command -v setsid >/dev/null; then
  setsid bash -c 'while kill -0 "$0" 2>/dev/null; do sleep 1; done
    [ -d "$2" ] && "$1" -D "$2/data" -m immediate stop && rm -rf "$2"' \
    "$$" "$db_pg_ctl" "$db_dir" </dev/null >/dev/null 2>&1 &
fi
"$db_initdb" -D "$db_dir/data" -U postgres -A trust -E UTF8 --no-locale >"$db_dir/log" 2>&1 ||
  db_not_run "the throwaway database did not initialise"
db_port=""
for db_try in 1 2 3; do
  db_try_port=$((20000 + RANDOM % 20000))
  "$db_pg_ctl" -D "$db_dir/data" -l "$db_dir/log" -w -o \
    "-p $db_try_port -c listen_addresses=@HOST@ -c unix_socket_directories=" start \
    >/dev/null 2>&1 && db_port=$db_try_port && break
done
[ -n "$db_port" ] || db_not_run "the throwaway database did not start"
unset @P@WORKER_PORTS
export @P@HOST=@HOST@ @P@PORT="$db_port" @P@USER=postgres @P@PASSWORD=throwaway @P@DB=postgres
db_run
"""


class HandlerCheckDatabase:
    """One pure decision: run the command as it is, or around an offered database."""

    def handle(self, request: ModelCheckDatabaseRequest) -> ModelCheckDatabaseResult:
        files = self._named_test_files(request.command)
        if not files:
            return ModelCheckDatabaseResult(script=request.command)
        script = _SCRIPT
        for token, value in (
            ("@MARKER@", DATABASE_NOT_AVAILABLE_MARKER),
            ("@EXIT@", str(DATABASE_NOT_RUN_EXIT)),
            ("@FILES@", " ".join(files)),
            ("@P@", request.variable_prefix),
            ("@HOST@", shlex.quote(request.server_host)),
            ("@DIRECTORIES@", " ".join(request.server_directories) or '""'),
            # Last, so nothing inside the command is read as a token.
            ("@COMMAND@", shlex.quote(request.command)),
        ):
            script = script.replace(token, value)
        return ModelCheckDatabaseResult(script=script)

    def _named_test_files(self, command: str) -> list[str]:
        """The python files a test or interpreter command names, as shell words."""
        try:
            words = shlex.split(command, comments=True)
        except ValueError:
            return []
        if not any(
            w.rsplit("/", 1)[-1].startswith(("pytest", "python")) for w in words
        ):
            return []
        names = (word.split("::", 1)[0] for word in words)
        return [n for n in names if n.endswith(".py") and _PLAIN_WORD.fullmatch(n)]
