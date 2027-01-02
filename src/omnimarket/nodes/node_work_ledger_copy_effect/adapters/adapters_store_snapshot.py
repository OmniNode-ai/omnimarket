# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The real seams of the settings-store and key-store dumps (OMN-27588).

Each of the three stores is a Postgres pod in the lab cluster. ``psql`` and ``pg_dump`` run inside that pod over its local
socket, so no password is read, passed or written on any host. The dump streams from the pod through this process's
pipe to the second lab host over ssh, and the restore drill runs in a throwaway pod that is always deleted.

The workflow server's store is a SQLite file in its pod (OMN-18944). A program inside the pod takes the copy
with SQLite's online backup, so the live file is only read, and states the copy's digest, size and row counts;
the restore drill opens a scratch copy of the dump on the second host, checks it and counts it again.

A store's rows and values never leave these pipes: no message built here carries a child's output or error text,
only the step that failed and its exit code.
"""

from __future__ import annotations

import json
import re
import shlex
import subprocess

from omnimarket.nodes.node_work_ledger_copy_effect.adapters.adapters_real import (
    Runner,
    run_command,
)
from omnimarket.nodes.node_work_ledger_copy_effect.models.model_work_ledger_store_snapshot import (
    SQLITE_STORE,
    ModelDailyStoreDumps,
    ModelLane,
    ModelLaneDatabases,
    ModelLaneListing,
    ModelSqliteStore,
    ModelStoreDatabase,
    ModelStoreManifest,
    ModelStoreTableCount,
)
from omnimarket.nodes.node_work_ledger_copy_effect.protocols import CopyStepError

_SSH = ("ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10")
_RUN_ID = re.compile(r"^[0-9]{8}T[0-9]{6}Z$")
_DUMP = "store.dump"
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


_DEPLOYMENT = "deployment/"

_DATABASES_SQL = "select datname from pg_database where not datistemplate order by 1"

#: Runs on the second host: a throwaway server in its container engine, restored from the dump and counted. Its data
#: directory sits beside the copies, on the same volume, and goes with the container whatever happens.
_DRILL = """set -eu
W="$(mktemp -d {directory}/.drill.XXXXXX)"
trap '{engine} rm -f {name} >/dev/null 2>&1 || true; rm -rf "$W"' EXIT
{engine} run -d --name {name} --user "$(id -u):$(id -g)" -v "$W":/scratch -e PGDATA=/scratch/data \
  -e POSTGRES_HOST_AUTH_METHOD=trust --memory {memory} {image} -c listen_addresses=127.0.0.1 >/dev/null
i=0
until {engine} exec {name} pg_isready -U postgres -h 127.0.0.1 >/dev/null 2>&1; do
  i=$((i+1)); [ "$i" -lt {wait} ] || exit 4; sleep 1
done
{engine} exec {name} createdb -U postgres scratch >&2
{engine} exec -i {name} pg_restore -U postgres -d scratch --no-owner --no-privileges --exit-on-error < {dump} >&2
{engine} exec {name} psql -U postgres -d scratch -X -q -At -v ON_ERROR_STOP=1 -c {count}
"""


class KubeStoreDumps:
    """Dump, restore and compare reads for the stores the overlay names."""

    def __init__(
        self,
        settings: ModelDailyStoreDumps,
        run: Runner = run_command,
        *,
        lanes: ModelLaneDatabases | None = None,
    ) -> None:
        # given ``lanes``, the stores are the lane databases and their copies go where the lane settings say
        self._lanes = lanes
        self._s = (
            settings
            if lanes is None
            else settings.model_copy(
                update={
                    name: getattr(lanes, name)
                    for name in (
                        "ssh_target",
                        "directory",
                        "keep",
                        "min_free_bytes",
                        "drill_image",
                        "drill_memory_limit",
                        "timeout_seconds",
                    )
                }
            )
        )
        self._run = run

    def declared_stores(self) -> tuple[str, ...]:
        return self._lanes.stores() if self._lanes else self._s.declared_stores()

    def _database(self, store: str) -> ModelStoreDatabase:
        if self._lanes is None:
            return self._s.database(store)
        lane, database = self._lanes.lane_of(store)
        return ModelStoreDatabase(
            pod=lane.pod.removeprefix(_DEPLOYMENT), database=database
        )

    def _pod(self, store: str) -> str:
        """The name of the pod that holds one store."""
        if self._lanes is None:
            return self._s.database(store).pod
        return self._lane_pod(self._lanes.lane_of(store)[0])

    def _lane_pod(self, lane: ModelLane) -> str:
        """The lane's pod; for a deployment, the one running pod it owns now. ``CopyStepError`` otherwise."""
        name = lane.pod.removeprefix(_DEPLOYMENT)
        if name == lane.pod:
            return name
        done = self._shell(
            "lane-pod",
            self._kube(
                "get",
                "pods",
                "--field-selector=status.phase=Running",
                "-o",
                "name",
                namespace=lane.namespace,
            ),
        )
        # a deployment's pod is <name>-<replica set hash>-<five characters>
        owned = re.compile(rf"pod/({re.escape(name)}-[a-z0-9]+-[a-z0-9]{{5}})")
        pods = [
            found[1]
            for line in done.stdout.splitlines()
            if (found := owned.fullmatch(line.strip()))
        ]
        if len(pods) != 1:
            raise CopyStepError(
                "lane-pod", f"the lane deployment has {len(pods)} running pods"
            )
        return pods[0]

    def _namespace(self, store: str) -> str:
        if self._lanes is None:
            return self._s.namespace
        return self._lanes.lane_of(store)[0].namespace

    def unlisted_databases(self) -> ModelLaneListing:
        """Ask every lane pod which databases it holds; name those in neither list and the pods not answering."""
        unlisted: list[str] = []
        unread: list[str] = []
        for lane in self._lanes.lanes if self._lanes else ():
            script = (
                'U="${POSTGRES_USER:-postgres}"; exec psql -U "$U" -d "${POSTGRES_DB:-$U}" -X -q -At '
                f"-v ON_ERROR_STOP=1 -c {shlex.quote(_DATABASES_SQL)}"
            )
            try:
                done = self._shell(
                    "list",
                    self._inside(
                        self._lane_pod(lane),
                        script,
                        stdin=False,
                        namespace=lane.namespace,
                    ),
                )
            except CopyStepError:
                unread.append(lane.lane)
                continue
            held = [n.strip() for n in done.stdout.splitlines() if n.strip()]
            if not held:
                unread.append(lane.lane)
                continue
            known = {*lane.copy_databases, *lane.throwaway_databases}
            unlisted += [f"{lane.lane}.{n}" for n in held if n not in known]
        return ModelLaneListing(unlisted=tuple(unlisted), unread=tuple(unread))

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

    def _inside(
        self,
        pod: str,
        script: str,
        *,
        stdin: bool = True,
        namespace: str | None = None,
    ) -> str:
        flag = ["-i"] if stdin else []
        return self._kube(
            "exec", *flag, pod, "--", "sh", "-c", script, namespace=namespace
        )

    def _login(self, store: str) -> str:
        """Shell that names the database user and database from the pod's own environment."""
        name = self._database(store).database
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
        pod = sqlite.pod if sqlite else self._pod(store)
        done = self._shell(
            "holder",
            self._kube(
                "get",
                "pod",
                pod,
                "-o",
                "jsonpath={.spec.nodeName}",
                namespace=sqlite.namespace if sqlite else self._namespace(store),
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
    def _receive(self, run_dir: str) -> str:
        """Shell that writes stdin to the run's dump file on the second host, for the owner alone."""
        receive = shlex.quote(
            f"umask 077; mkdir -p {shlex.quote(run_dir)} && cat > {shlex.quote(f'{run_dir}/{_DUMP}')}"
        )
        return f"{shlex.join(_SSH)} {shlex.quote(self._s.ssh_target)} {receive}"

    def _dump_sqlite(
        self, sqlite: ModelSqliteStore, store: str, run_id: str
    ) -> ModelStoreManifest:
        run_dir = self._run_dir(store, run_id)
        container = ["-c", sqlite.container] if sqlite.container else []
        take = self._kube(
            "exec",
            sqlite.pod,
            *container,
            "--",
            "python3",
            "-I",
            "-c",
            _SQLITE_DUMP,
            sqlite.path,
            namespace=sqlite.namespace,
        )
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
        pod = self._pod(store)
        namespace = self._namespace(store)
        run_dir = self._run_dir(store, run_id)
        login = self._login(store)
        psql = self._inside(
            pod,
            login + 'exec psql -U "$U" -d "$D" -X -q -At -v ON_ERROR_STOP=1',
            namespace=namespace,
        )
        # the snapshot id arrives on stdin, so it is never spliced into a command line
        tables = self._database(store).tables
        # ``--strict-names``: a named table that is not there fails the dump
        only = "".join(f" -t {name}" for name in tables)
        only = f" --strict-names{only}" if tables else ""
        pg_dump = self._inside(
            pod,
            login
            + 'read -r S; exec pg_dump -U "$U" -d "$D" -Fc -Z 6 --snapshot="$S"'
            + only,
            namespace=namespace,
        )
        send = self._receive(run_dir)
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
                'T="$(mktemp -d)"',
                "trap 'rm -rf \"$T\"' EXIT",
                (
                    f"printf '%s\\n' \"$SNAP\" | {pg_dump} "
                    '| tee >(sha256sum | cut -d" " -f1 > "$T/sha") >(wc -c > "$T/n") '
                    f"| {send}"
                ),
                'for i in $(seq 1 100); do [ -s "$T/sha" ] && [ -s "$T/n" ] && break; sleep 0.1; done',
                'echo "DUMP|$(cat "$T/sha")|$(tr -d " \\n" < "$T/n")"',
                'echo "COMMIT;" >&"${P[1]}"',
                'echo "\\q" >&"${P[1]}"',
                'wait "$PSQL_PID" || true',
            ]
        )
        out = self._shell("dump", script, bash=True).stdout
        sha, size = "", 0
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
            )
        except ValueError as exc:
            # a store that yields no table was not read; its values are never quoted
            raise CopyStepError("dump", "the dump read no table or no bytes") from exc

    def digest(self, store: str, run_id: str) -> tuple[str, int]:
        path = shlex.quote(f"{self._run_dir(store, run_id)}/{_DUMP}")
        out = self._on_target(
            "digest",
            f'echo "$(sha256sum < {path} | cut -d" " -f1) $(stat -c %s {path})"',
        ).split()
        try:
            return out[0], int(out[1])
        except (IndexError, ValueError) as exc:
            raise CopyStepError("digest", "the stored dump could not be read") from exc

    # -- restore drill ----------------------------------------------------
    def restore(self, store: str, run_id: str) -> tuple[ModelStoreTableCount, ...]:
        if self._sqlite(store):
            return self._restore_sqlite(store, run_id)
        if self._lanes:
            return self._restore_on_target(self._lanes, store, run_id)
        s = self._s
        path = shlex.quote(f"{self._run_dir(store, run_id)}/{_DUMP}")
        name = f"store-drill-{store.replace('_', '-')}-{run_id.lower()}"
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
        create = self._inside(name, make, stdin=False)
        restore = self._inside(
            name,
            "exec pg_restore -U postgres -d scratch --no-owner --no-privileges --exit-on-error",
        )
        feed = shlex.join([*_SSH, s.ssh_target, f"cat {path}"])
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
            _count_sql(tables),
        )
        try:
            self._shell("restore-start", start)
            self._shell("restore-wait", wait)
            self._shell("restore-create", create)
            self._shell("restore", f"set -o pipefail; {feed} | {restore}", bash=True)
            return _parse_counts(self._shell("restore-count", count).stdout)
        except ValueError as exc:
            raise CopyStepError(
                "restore-count", "a restored count could not be read"
            ) from exc
        finally:
            remove = self._kube(
                "delete", "pod", name, "--ignore-not-found", "--wait=false"
            )
            self._run(["sh", "-c", remove], None, s.timeout_seconds)

    def _restore_on_target(
        self, lanes: ModelLaneDatabases, store: str, run_id: str
    ) -> tuple[ModelStoreTableCount, ...]:
        path = f"{self._run_dir(store, run_id)}/{_DUMP}"
        name = f"store-drill-{re.sub(r'[^a-z0-9]', '-', store)}-{run_id.lower()}"
        # the engine writes ``2g`` where the cluster writes ``2Gi``
        memory = lanes.drill_memory_limit[:-1].lower()
        script = _DRILL.format(
            directory=shlex.quote(self._s.directory),
            engine=shlex.join(lanes.drill_engine_argv),
            name=shlex.quote(name),
            memory=memory,
            image=shlex.quote(self._s.drill_image),
            wait=self._s.timeout_seconds,
            dump=shlex.quote(path),
            count=shlex.quote(_count_sql(())),
        )
        out = self._on_target("restore", script)
        try:
            return _parse_counts(out)
        except ValueError as exc:
            raise CopyStepError(
                "restore-count", "a restored count could not be read"
            ) from exc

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
