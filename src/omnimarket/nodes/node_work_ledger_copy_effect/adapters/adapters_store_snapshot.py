# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The real seams of the settings-store and key-store dumps (OMN-27588).

Each of the three stores is a Postgres pod in the lab cluster. ``psql`` and ``pg_dump`` run inside that pod over its local
socket, so no password is read, passed or written on any host. The dump streams from the pod through this process's
pipe to the second lab host over ssh, and the restore drill runs in a throwaway pod that is always deleted.

The workflow server's store is a SQLite file in its pod (OMN-18944). A program inside the pod takes the copy
with SQLite's online backup, so the live file is only read, and states the copy's digest, size and row counts;
the restore drill opens a scratch copy of the dump on the second host, checks it and counts it again.

With a recipient certificate declared, ``openssl cms`` encrypts the stream to that public certificate on this
host, so the second host receives no open dump. The private half is not on any lab host, so the restore drill
takes the same stream while it is dumped and the stored file is never decrypted.

A store's rows and values never leave these pipes: no message built here carries a child's output or error text,
only the step that failed and its exit code.
"""

from __future__ import annotations

import json
import re
import shlex
import subprocess
import sys

from omnimarket.nodes.node_work_ledger_copy_effect.adapters.adapters_real import (
    Runner,
    run_command,
)
from omnimarket.nodes.node_work_ledger_copy_effect.models.model_work_ledger_store_snapshot import (
    SQLITE_STORE,
    ModelDailyStoreDumps,
    ModelSqliteStore,
    ModelStoreManifest,
    ModelStoreTableCount,
)
from omnimarket.nodes.node_work_ledger_copy_effect.protocols import CopyStepError

_SSH = ("ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10")
_RUN_ID = re.compile(r"^[0-9]{8}T[0-9]{6}Z$")
_DUMP = "store.dump"
_ENCRYPTED_DUMP = "store.dump.cms"
_FINGERPRINT = re.compile(r"=([0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){31})\s*$")
_MANIFEST = "manifest.json"
_VERIFIED = "VERIFIED"
_MARKER_READ_SECONDS = 60

#: One line per user table, ``T|<schema.table>|<row count>``, counted inside the caller's transaction.
_COUNT_SQL = (
    "select 'T|' || n.nspname || '.' || c.relname || '|' || (xpath('/row/c/text()', query_to_xml("
    "format('select count(*) as c from %I.%I', n.nspname, c.relname), false, true, '')))[1]::text "
    "from pg_class c join pg_namespace n on n.oid = c.relnamespace "
    "where c.relkind = 'r' and n.nspname not in ('pg_catalog', 'information_schema') "
    "and n.nspname not like 'pg_toast%'{only} order by n.nspname, c.relname;"
)


def _count_sql(tables: tuple[str, ...]) -> str:
    """The count query over every user table, or over the named ``schema.table`` set only."""
    names = ", ".join(f"'{name}'" for name in tables)
    only = f" and n.nspname || '.' || c.relname in ({names})" if tables else ""
    return _COUNT_SQL.replace("{only}", only)


def _parse_counts(out: str) -> tuple[ModelStoreTableCount, ...]:
    tables = []
    for line in out.splitlines():
        if not line.startswith("T|"):
            continue
        name, _, count = line[2:].rpartition("|")
        tables.append(ModelStoreTableCount(table=name, row_count=int(count)))
    return tuple(tables)


#: Prints ``T|<table>|<row count>`` for every table of the open database ``db``.
_SQLITE_COUNT = """
for (name,) in db.execute("select name from sqlite_master where type='table' and name not like 'sqlite_%' order by name").fetchall():
    quoted = '"' + name.replace('"', '""') + '"'
    print(f"T|{name}|{db.execute('select count(*) from ' + quoted).fetchone()[0]}", file=out)
"""

#: Runs inside the pod. The copy goes to stdout; its digest, size and counts go to stderr. The source is opened
#: read only, so a missing file is an error and never a new empty database.
_SQLITE_DUMP = (
    """
import hashlib, pathlib, shutil, sqlite3, sys, tempfile
out = sys.stderr
with tempfile.TemporaryDirectory() as work:
    copy = pathlib.Path(work) / "copy.db"
    live = sqlite3.connect(pathlib.Path(sys.argv[1]).as_uri() + "?mode=ro", uri=True, timeout=60)
    db = sqlite3.connect(copy)
    live.backup(db)
    live.close()
"""
    + "".join(f"    {line}\n" for line in _SQLITE_COUNT.strip().splitlines())
    + """    db.close()
    with copy.open("rb") as held:
        print(f"H|{hashlib.file_digest(held, 'sha256').hexdigest()}|{copy.stat().st_size}", file=out)
    with copy.open("rb") as held:
        shutil.copyfileobj(held, sys.stdout.buffer)
"""
)

#: The same for an encrypted copy: the pod holds its copy in memory, so no open dump file is written.
_SQLITE_DUMP_IN_MEMORY = (
    """
import hashlib, pathlib, sqlite3, sys
out = sys.stderr
live = sqlite3.connect(pathlib.Path(sys.argv[1]).as_uri() + "?mode=ro", uri=True, timeout=60)
db = sqlite3.connect(":memory:")
db.execute(f"pragma page_size={live.execute('pragma page_size').fetchone()[0]}")
live.backup(db)
live.close()
"""
    + _SQLITE_COUNT.lstrip()
    + """held = db.serialize()
db.close()
print(f"H|{hashlib.sha256(held).hexdigest()}|{len(held)}", file=out)
sys.stdout.buffer.write(held)
"""
)

#: Runs on this host over the dump stream: restore it in memory, check it, count it. Bytes 18 and 19 of the
#: header mark a write-ahead log, which a database held in memory cannot have, so the checked copy clears them.
_SQLITE_STREAM_CHECK = """
import hashlib, sqlite3, sys
out = sys.stdout
data = sys.stdin.buffer.read()
print(f"P|{hashlib.sha256(data).hexdigest()}|{len(data)}", file=out, flush=True)
if len(data) < 100:
    sys.exit(3)
db = sqlite3.connect(":memory:")
db.deserialize(data[:18] + bytes((1, 1)) + data[20:])
if db.execute("pragma integrity_check").fetchone()[0] != "ok":
    sys.exit(3)
""" + _SQLITE_COUNT.lstrip()

#: Runs on the second host: restore the dump to a scratch file beside it, check it, count it, remove it.
_SQLITE_RESTORE = (
    """
import pathlib, shutil, sqlite3, sys, tempfile
out = sys.stdout
dump = pathlib.Path(sys.argv[1])
with tempfile.TemporaryDirectory(dir=dump.parent) as work:
    scratch = pathlib.Path(work) / "scratch.db"
    shutil.copyfile(dump, scratch)
    db = sqlite3.connect(scratch)
    if db.execute("pragma integrity_check").fetchone()[0] != "ok":
        sys.exit(3)
"""
    + "".join(f"    {line}\n" for line in _SQLITE_COUNT.strip().splitlines())
    + """    db.close()
"""
)


class KubeStoreDumps:
    """Dump, restore and compare reads for the stores the overlay names."""

    def __init__(
        self, settings: ModelDailyStoreDumps, run: Runner = run_command
    ) -> None:
        self._s = settings
        self._run = run
        # the counts an encrypted dump restored from its own stream, by store and run
        self._restored: dict[tuple[str, str], tuple[ModelStoreTableCount, ...]] = {}

    def declared_stores(self) -> tuple[str, ...]:
        return self._s.declared_stores()

    def _sqlite(self, store: str) -> ModelSqliteStore | None:
        return self._s.temporal_store if store == SQLITE_STORE else None

    # -- command building -------------------------------------------------
    def _kube(self, *args: str, namespace: str | None = None) -> str:
        """One shell command that runs kubectl with ``args``, in the Postgres stores' namespace unless named."""
        s = self._s
        local = shlex.join([*s.kubectl_argv, "-n", namespace or s.namespace, *args])
        if s.kubectl_ssh_target is None:
            return local
        return shlex.join([*_SSH, s.kubectl_ssh_target, local])

    def _inside(self, pod: str, script: str, *, stdin: bool = True) -> str:
        flag = ["-i"] if stdin else []
        return self._kube("exec", *flag, pod, "--", "sh", "-c", script)

    def _login(self, store: str) -> str:
        """Shell that names the database user and database from the pod's own environment."""
        name = self._s.database(store).database
        database = shlex.quote(name) if name else '"${POSTGRES_DB:-$U}"'
        return f'U="${{POSTGRES_USER:-postgres}}"; D={database}; '

    def _shell(
        self, step: str, script: str, *, bash: bool = False
    ) -> subprocess.CompletedProcess[str]:
        argv = ["bash" if bash else "sh", "-c", script]
        done = self._run(argv, None, self._s.timeout_seconds)
        if done.returncode:
            raise CopyStepError(step, f"{step} exit {done.returncode}")
        return done

    def _on_target(self, step: str, command: str) -> str:
        return self._shell(
            step, shlex.join([*_SSH, self._s.ssh_target, command])
        ).stdout

    def _run_dir(self, store: str, run_id: str) -> str:
        if not _RUN_ID.match(run_id):
            raise CopyStepError("transfer", "run id is not a plain stamp")
        return f"{self._s.directory}/{store}/{run_id}"

    # -- reads ------------------------------------------------------------
    def holder_node(self, store: str) -> str:
        sqlite = self._sqlite(store)
        pod = sqlite.pod if sqlite else self._s.database(store).pod
        done = self._shell(
            "holder",
            self._kube(
                "get",
                "pod",
                pod,
                "-o",
                "jsonpath={.spec.nodeName}",
                namespace=sqlite.namespace if sqlite else None,
            ),
        )
        name = done.stdout.strip()
        if not name:
            raise CopyStepError("holder", "the pod's node could not be read")
        return name

    def target_host(self) -> str:
        name = self._on_target("target", "hostname").strip()
        if not name:
            raise CopyStepError("target", "the second host's name could not be read")
        return name

    def free_bytes(self) -> int:
        directory = shlex.quote(self._s.directory)
        out = self._on_target(
            "space",
            f"umask 077; mkdir -p {directory} && df -B1 --output=avail {directory} | tail -n 1",
        )
        try:
            return int(out.strip())
        except ValueError as exc:
            raise CopyStepError("space", "free space could not be read") from exc

    def newest_verified(self, store: str) -> str | None:
        """The newest run directory of ``store`` that holds the verified marker; none when there is none.

        The read is bounded well under the hourly unit's run limit, so a host that hangs on one store still leaves
        time to read the others.
        """
        directory = shlex.quote(f"{self._s.directory}/{store}")
        command = (
            f"if [ -d {directory} ]; then for d in $(ls -1 {directory}); do "
            f'if [ -f {directory}/"$d"/{_VERIFIED} ]; then echo "$d"; fi; done; fi'
        )
        done = self._run(
            [*_SSH, self._s.ssh_target, command],
            None,
            min(self._s.timeout_seconds, _MARKER_READ_SECONDS),
        )
        if done.returncode:
            raise CopyStepError("marker", f"marker read exit {done.returncode}")
        runs = [n for n in done.stdout.split() if _RUN_ID.match(n)]
        return max(runs, default=None)

    # -- dump -------------------------------------------------------------
    def _stored_name(self) -> str:
        return _DUMP if self._s.recipient_certificate is None else _ENCRYPTED_DUMP

    def _receive(self, run_dir: str) -> str:
        """Shell that writes stdin to the run's dump file on the second host, for the owner alone."""
        receive = shlex.quote(
            f"umask 077; mkdir -p {shlex.quote(run_dir)} && cat > {shlex.quote(f'{run_dir}/{self._stored_name()}')}"
        )
        return f"{shlex.join(_SSH)} {shlex.quote(self._s.ssh_target)} {receive}"

    # -- encrypted stream -------------------------------------------------
    def _recipient(self) -> str:
        """The declared certificate's fingerprint; a file that is no readable certificate stops the store."""
        certificate = self._s.recipient_certificate or ""
        done = self._run(
            [
                "openssl",
                "x509",
                "-noout",
                "-fingerprint",
                "-sha256",
                "-in",
                certificate,
            ],
            None,
            self._s.timeout_seconds,
        )
        found = _FINGERPRINT.search(done.stdout)
        if done.returncode or not found:
            raise CopyStepError(
                "recipient", "the declared recipient certificate cannot be read"
            )
        return found.group(1).replace(":", "").lower()

    def _encrypted_stream(
        self, take: str, prove: str, run_dir: str, stdin: str = ""
    ) -> str:
        """Run ``take`` once; its bytes are restored by ``prove`` and stored encrypted, side by side.

        Prints ``RC|take|encrypt|prove`` with the three exit codes and ``DUMP|sha256|bytes`` of the stored file.
        The open bytes pass through pipes only: the named pipe holds none of them on disk.
        """
        encrypt = shlex.join(
            [
                *("openssl", "cms", "-encrypt", "-binary", "-stream", "-aes-256-cbc"),
                *("-outform", "DER", "-recip", self._s.recipient_certificate or ""),
            ]
        )
        script = "\n".join(
            [
                "set -uo pipefail",
                # each part's exit code is read below, so a failed part must not end the script first
                "set +e",
                "umask 077",
                'W="$(mktemp -d)"',
                "trap 'rm -rf \"$W\"' EXIT",
                'mkfifo "$W/open"',
                (
                    f'{{ {encrypt} < "$W/open" '
                    '| tee >(sha256sum | cut -d" " -f1 > "$W/sha") >(wc -c > "$W/n") '
                    f"| {self._receive(run_dir)}; }} &"
                ),
                'ENC="$!"',
                # the drill drains what it did not read, so a failed restore does not cut the stored copy short
                (
                    f'{stdin}{take} | tee "$W/open" '
                    f'| {{ {prove}; R="$?"; cat >/dev/null; exit "$R"; }}'
                ),
                'RC=("${PIPESTATUS[@]}")',
                'wait "$ENC"; E="$?"',
                'for i in $(seq 1 100); do [ -s "$W/sha" ] && [ -s "$W/n" ] && break; sleep 0.1; done',
                f'echo "RC|${{RC[{1 if stdin else 0}]}}|$E|${{RC[{3 if stdin else 2}]}}"',
                'echo "DUMP|$(cat "$W/sha")|$(tr -d " \\n" < "$W/n")"',
            ]
        )
        return script

    @staticmethod
    def _stream_codes(out: str) -> tuple[str, int]:
        """Raise for the part of the stream that failed; return the stored file's digest and size."""
        codes: tuple[str, ...] = ()
        sha, size = "", 0
        for line in out.splitlines():
            parts = line.split("|")
            if parts[0] == "RC" and len(parts) == 4:
                codes = tuple(parts[1:])
            if parts[0] == "DUMP" and len(parts) == 3:
                sha, size = parts[1], int(parts[2] or 0)
        if not codes:
            raise CopyStepError("dump", "the dump stream reported no result")
        # a failed encryption breaks the stream under the dump, so it is read first
        for step, label, code in (
            ("encrypt", "encrypt or store", codes[1]),
            ("dump", "dump", codes[0]),
            ("restore", "restore", codes[2]),
        ):
            if code != "0":
                raise CopyStepError(step, f"{label} exit {code}")
        return sha, size

    def _dump_sqlite(
        self, sqlite: ModelSqliteStore, store: str, run_id: str
    ) -> ModelStoreManifest:
        run_dir = self._run_dir(store, run_id)
        recipient = None if self._s.recipient_certificate is None else self._recipient()
        container = ["-c", sqlite.container] if sqlite.container else []
        take = self._kube(
            "exec",
            sqlite.pod,
            *container,
            "--",
            "python3",
            "-I",
            "-c",
            _SQLITE_DUMP if recipient is None else _SQLITE_DUMP_IN_MEMORY,
            sqlite.path,
            namespace=sqlite.namespace,
        )
        if recipient is not None:
            return self._dump_sqlite_encrypted(take, store, run_id, recipient)
        script = "\n".join(
            [
                "set -euo pipefail",
                'T="$(mktemp -d)"',
                "trap 'rm -rf \"$T\"' EXIT",
                f'{take} 2>"$T/facts" | {self._receive(run_dir)}',
                'cat "$T/facts"',
            ]
        )
        out = self._shell("dump", script, bash=True).stdout
        sha, size = "", 0
        for line in out.splitlines():
            parts = line.split("|")
            if parts[0] == "H" and len(parts) == 3:
                sha, size = parts[1], int(parts[2] or 0)
        try:
            return ModelStoreManifest(
                store=store,
                run_id=run_id,
                tables=_parse_counts(out),
                dump_sha256=sha,
                dump_bytes=size,
            )
        except ValueError as exc:
            raise CopyStepError("dump", "the dump read no table or no bytes") from exc

    def _dump_sqlite_encrypted(
        self, take: str, store: str, run_id: str, recipient: str
    ) -> ModelStoreManifest:
        check = shlex.join([sys.executable, "-I", "-c", _SQLITE_STREAM_CHECK])
        script = self._encrypted_stream(
            f'{take} 2>"$W/facts"', check, self._run_dir(store, run_id)
        )
        script += '\ncat "$W/facts"'
        out = self._shell("dump", script, bash=True).stdout
        lines = out.splitlines()
        # the check on this host prints before the stream's codes, the pod's facts are printed after them
        end = next((i for i, x in enumerate(lines) if x.startswith("RC|")), len(lines))
        restored, facts = "\n".join(lines[:end]), "\n".join(lines[end:])
        taken = [x.split("|")[1:] for x in facts.splitlines() if x.startswith("H|")]
        proven = [x.split("|")[1:] for x in restored.splitlines() if x.startswith("P|")]
        differ = CopyStepError(
            "stream", "the restored bytes differ from the pod's copy"
        )
        try:
            sha, size = self._stream_codes(out)
        except CopyStepError as exc:
            # a copy cut short does not restore either; name the transfer, which is what failed
            if exc.step == "restore" and taken != proven:
                raise differ from exc
            raise
        if not taken or taken != proven:
            raise differ
        try:
            manifest = ModelStoreManifest(
                store=store,
                run_id=run_id,
                tables=_parse_counts(facts),
                dump_sha256=sha,
                dump_bytes=size,
                recipient_sha256=recipient,
            )
            self._restored[(store, run_id)] = _parse_counts(restored)
        except ValueError as exc:
            raise CopyStepError("dump", "the dump read no table or no bytes") from exc
        return manifest

    def _restore_sqlite(
        self, store: str, run_id: str
    ) -> tuple[ModelStoreTableCount, ...]:
        path = f"{self._run_dir(store, run_id)}/{_DUMP}"
        out = self._on_target(
            "restore",
            shlex.join(["python3", "-I", "-c", _SQLITE_RESTORE, path]),
        )
        try:
            return _parse_counts(out)
        except ValueError as exc:
            raise CopyStepError(
                "restore-count", "a restored count could not be read"
            ) from exc

    def dump(self, store: str, run_id: str) -> ModelStoreManifest:
        sqlite = self._sqlite(store)
        if sqlite:
            return self._dump_sqlite(sqlite, store, run_id)
        if self._s.recipient_certificate is not None:
            return self._dump_encrypted(store, run_id)
        return self._dump_postgres(store, run_id, None)

    def _dump_encrypted(self, store: str, run_id: str) -> ModelStoreManifest:
        """Start the drill pod first, so the one dump stream is both restored there and stored encrypted."""
        recipient = self._recipient()
        name = self._drill_name(store, run_id)
        try:
            self._drill_start(store, name)
            manifest = self._dump_postgres(store, run_id, (name, recipient))
            self._restored[(store, run_id)] = self._drill_count(store, name)
            return manifest
        finally:
            self._drill_remove(name)

    def _dump_postgres(
        self, store: str, run_id: str, drill: tuple[str, str] | None
    ) -> ModelStoreManifest:
        """``drill`` names the started drill pod and the recipient of an encrypted copy; none stores as dumped."""
        pod = self._s.database(store).pod
        run_dir = self._run_dir(store, run_id)
        login = self._login(store)
        psql = self._inside(
            pod, login + 'exec psql -U "$U" -d "$D" -X -q -At -v ON_ERROR_STOP=1'
        )
        # the snapshot id arrives on stdin, so it is never spliced into a command line
        tables = self._s.database(store).tables
        # ``--strict-names``: a named table that is not there fails the dump
        only = "".join(f" -t {name}" for name in tables)
        only = f" --strict-names{only}" if tables else ""
        pg_dump = self._inside(
            pod,
            login
            + 'read -r S; exec pg_dump -U "$U" -d "$D" -Fc -Z 6 --snapshot="$S"'
            + only,
        )
        if drill is None:
            stream = [
                'T="$(mktemp -d)"',
                "trap 'rm -rf \"$T\"' EXIT",
                (
                    f"printf '%s\\n' \"$SNAP\" | {pg_dump} "
                    '| tee >(sha256sum | cut -d" " -f1 > "$T/sha") >(wc -c > "$T/n") '
                    f"| {self._receive(run_dir)}"
                ),
                'for i in $(seq 1 100); do [ -s "$T/sha" ] && [ -s "$T/n" ] && break; sleep 0.1; done',
                'echo "DUMP|$(cat "$T/sha")|$(tr -d " \\n" < "$T/n")"',
            ]
        else:
            stream = [
                self._encrypted_stream(
                    pg_dump,
                    self._drill_restore(drill[0]),
                    run_dir,
                    stdin="printf '%s\\n' \"$SNAP\" | ",
                ),
                "set -e",
            ]
        script = "\n".join(
            [
                "set -euo pipefail",
                "umask 077",
                f"coproc P {{ {psql}; }}",
                'PSQL_PID="$P_PID"',
                'echo "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;" >&"${P[1]}"',
                'echo "SELECT pg_export_snapshot();" >&"${P[1]}"',
                'IFS= read -r -u "${P[0]}" SNAP',
                f'echo {shlex.quote(_count_sql(tables))} >&"${{P[1]}}"',
                'echo "SELECT \'END\';" >&"${P[1]}"',
                'while IFS= read -r -u "${P[0]}" LINE; do [ "$LINE" = END ] && break; echo "$LINE"; done',
                '[ "$LINE" = END ]',
                *stream,
                'echo "COMMIT;" >&"${P[1]}"',
                'echo "\\q" >&"${P[1]}"',
                'wait "$PSQL_PID" || true',
            ]
        )
        out = self._shell("dump", script, bash=True).stdout
        sha, size = "", 0
        if drill is not None:
            sha, size = self._stream_codes(out)
        for line in out.splitlines():
            parts = line.split("|")
            if parts[0] == "DUMP" and len(parts) == 3:
                sha, size = parts[1], int(parts[2] or 0)
        try:
            return ModelStoreManifest(
                store=store,
                run_id=run_id,
                tables=_parse_counts(out),
                dump_sha256=sha,
                dump_bytes=size,
                recipient_sha256=None if drill is None else drill[1],
            )
        except ValueError as exc:
            # a store that yields no table was not read; its values are never quoted
            raise CopyStepError("dump", "the dump read no table or no bytes") from exc

    def digest(self, store: str, run_id: str) -> tuple[str, int]:
        path = shlex.quote(f"{self._run_dir(store, run_id)}/{self._stored_name()}")
        out = self._on_target(
            "digest",
            f'echo "$(sha256sum < {path} | cut -d" " -f1) $(stat -c %s {path})"',
        ).split()
        try:
            return out[0], int(out[1])
        except (IndexError, ValueError) as exc:
            raise CopyStepError("digest", "the stored dump could not be read") from exc

    # -- restore drill ----------------------------------------------------
    def _drill_name(self, store: str, run_id: str) -> str:
        return f"store-drill-{store.replace('_', '-')}-{run_id.lower()}"

    def _drill_start(self, store: str, name: str) -> None:
        """Start the throwaway pod and make the empty scratch database in it."""
        s = self._s
        overrides = json.dumps(
            {
                "spec": {
                    "containers": [
                        {
                            "name": name,
                            "image": s.drill_image,
                            # ``--overrides`` replaces the whole container list, so a
                            # ``kubectl run --env`` flag would be dropped with it
                            "env": [
                                {"name": "POSTGRES_HOST_AUTH_METHOD", "value": "trust"}
                            ],
                            # no password, so the restored copy answers inside the pod only
                            "args": ["-c", "listen_addresses=127.0.0.1"],
                            "resources": {"limits": {"memory": s.drill_memory_limit}},
                        }
                    ]
                }
            },
            separators=(",", ":"),
        )
        start = self._kube(
            "run",
            name,
            f"--image={s.drill_image}",
            "--restart=Never",
            f"--overrides={overrides}",
        )
        # the image's init server listens on the socket only, so a TCP answer is the final server
        ready = self._inside(name, "pg_isready -h 127.0.0.1", stdin=False)
        wait = (
            f"for i in $(seq 1 {s.timeout_seconds}); do {ready} >/dev/null 2>&1 && exit 0; "
            "sleep 1; done; exit 1"
        )
        tables = s.database(store).tables
        # a dump of named tables carries no CREATE SCHEMA of its own
        schemas = sorted({t.split(".", 1)[0] for t in tables} - {"public"})
        make = "createdb -U postgres scratch" + "".join(
            f" && psql -U postgres -d scratch -q -v ON_ERROR_STOP=1 -c 'create schema {schema}'"
            for schema in schemas
        )
        self._shell("restore-start", start)
        self._shell("restore-wait", wait)
        self._shell("restore-create", self._inside(name, make, stdin=False))

    def _drill_restore(self, name: str) -> str:
        """Shell that restores the dump on stdin into the drill pod's scratch database."""
        return self._inside(
            name,
            "exec pg_restore -U postgres -d scratch --no-owner --no-privileges --exit-on-error",
        )

    def _drill_count(self, store: str, name: str) -> tuple[ModelStoreTableCount, ...]:
        count = self._kube(
            "exec",
            name,
            "--",
            "psql",
            "-U",
            "postgres",
            "-d",
            "scratch",
            "-X",
            "-q",
            "-At",
            "-v",
            "ON_ERROR_STOP=1",
            "-c",
            _count_sql(self._s.database(store).tables),
        )
        try:
            return _parse_counts(self._shell("restore-count", count).stdout)
        except ValueError as exc:
            raise CopyStepError(
                "restore-count", "a restored count could not be read"
            ) from exc

    def _drill_remove(self, name: str) -> None:
        remove = self._kube("delete", "pod", name, "--ignore-not-found", "--wait=false")
        self._run(["sh", "-c", remove], None, self._s.timeout_seconds)

    def restore(self, store: str, run_id: str) -> tuple[ModelStoreTableCount, ...]:
        if self._s.recipient_certificate is not None:
            proven = self._restored.get((store, run_id))
            if proven is None:
                raise CopyStepError(
                    "restore", "an encrypted copy is never restored from storage"
                )
            return proven
        if self._sqlite(store):
            return self._restore_sqlite(store, run_id)
        path = shlex.quote(f"{self._run_dir(store, run_id)}/{_DUMP}")
        name = self._drill_name(store, run_id)
        feed = shlex.join([*_SSH, self._s.ssh_target, f"cat {path}"])
        try:
            self._drill_start(store, name)
            self._shell(
                "restore",
                f"set -o pipefail; {feed} | {self._drill_restore(name)}",
                bash=True,
            )
            return self._drill_count(store, name)
        finally:
            self._drill_remove(name)

    # -- keep -------------------------------------------------------------
    def mark_verified(self, manifest: ModelStoreManifest) -> None:
        run_dir = self._run_dir(manifest.store, manifest.run_id)
        body = shlex.quote(manifest.model_dump_json())
        self._on_target(
            "mark",
            f"umask 077; printf '%s\\n' {body} > {shlex.quote(f'{run_dir}/{_MANIFEST}')} && "
            f"date -u +%Y-%m-%dT%H:%M:%SZ > {shlex.quote(f'{run_dir}/{_VERIFIED}')}",
        )

    def prune(self, store: str) -> int:
        directory = f"{self._s.directory}/{store}"
        out = self._on_target("prune", f"ls -1 {shlex.quote(directory)}")
        runs = sorted(n for n in out.split() if _RUN_ID.match(n))
        doomed = runs[: -self._s.keep] if len(runs) > self._s.keep else []
        for name in doomed:
            self._on_target("prune", f"rm -rf {shlex.quote(f'{directory}/{name}')}")
        return len(doomed)
