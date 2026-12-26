# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The real seams of the daily database snapshot (OMN-27588).

The database is a lab Kubernetes pod reached over the network. Its login arrives as a URL in the environment variable the
overlay names (the unit's ``store_environment`` fills it from the settings store at start); it is split here into the
libpq environment of the one child that runs the dump script, so it is never on a command line, in the script, in a
file or in any message. The dump runs on this host with ``psql`` and ``pg_dump``, and its bytes travel over ssh to the
store host. The script is built here from names the overlay model validated.
"""

from __future__ import annotations

import json
import re
import shlex
import subprocess
import urllib.parse
from collections.abc import Mapping
from datetime import UTC, datetime

from omnimarket.nodes.node_work_ledger_copy_effect.adapters.adapters_real import (
    Runner,
    _first_line,
    expand_home,
    run_command,
)
from omnimarket.nodes.node_work_ledger_copy_effect.models import (
    KUBECTL_ENGINE,
    LEDGER_TABLES,
    ModelDailyManifest,
    ModelDailyOverlay,
    ModelDailyResult,
    ModelFreshnessResult,
    ModelTableFacts,
)
from omnimarket.nodes.node_work_ledger_copy_effect.models.model_work_ledger_store_snapshot import (
    ModelStoreSnapshotResult,
)
from omnimarket.nodes.node_work_ledger_copy_effect.protocols import CopyStepError

_SSH = ("ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10")
_RUN_ID = re.compile(r"^[0-9]{8}T[0-9]{6}Z$")
_CHILD_PATH = "/usr/local/bin:/usr/bin:/bin"
DUMP_NAME = "ledger_tables.dump"
FUNCTIONS_NAME = "trigger_functions.sql"
VERIFIED_NAME = "VERIFIED"


def _newest_sql(schema: str, table: str, order: str, key: str) -> str:
    """One query: ``<table>|<row count>|<key of the newest row>`` as one line."""
    desc = ", ".join(f"{col.strip()} desc" for col in order.split(","))
    return (
        f"select '{table}|' || (select count(*) from {schema}.{table}) || '|' || "
        f"coalesce((select {key} from {schema}.{table} order by {desc} limit 1), '');"
    )


def _trigger_functions_sql(schema: str) -> str:
    """One query: the definitions of the functions that triggers on the five ledger tables call."""
    names = ", ".join(f"'{name}'" for name, _o, _k in LEDGER_TABLES)
    return (
        "select coalesce(string_agg(pg_get_functiondef(f.oid) || ';', E'\\n'), '') from pg_proc f where f.oid in "
        "(select t.tgfoid from pg_trigger t join pg_class c on c.oid = t.tgrelid "
        "join pg_namespace n on n.oid = c.relnamespace "
        f"where n.nspname = '{schema}' and not t.tgisinternal and c.relname in ({names}));"
    )


def _kubernetes_quantity(limit: str) -> str:
    """A container engine's memory limit (``4g``) as the cluster's own quantity (``4Gi``)."""
    match = re.fullmatch(r"([0-9]+)([kmg]?)", limit.lower())
    if not match:
        return limit
    return match.group(1) + {"": "", "k": "Ki", "m": "Mi", "g": "Gi"}[match.group(2)]


def source_environment(overlay: ModelDailyOverlay, login: str) -> dict[str, str]:
    """The libpq environment of the dump child, split from the URL the overlay's variable carries.

    Every refusal names the variable and the field, never a value; the URL's own host must be the overlay's source host,
    so the same-host refusals judge the host the dump really reads."""
    name = overlay.source.dsn_env
    raw = login.strip()
    if not raw:
        raise CopyStepError(
            "dump",
            f"{name} is not set: the unit's store_environment fills it from the settings store at start",
        )
    try:
        url = urllib.parse.urlsplit(raw)
        host, port, user, password = url.hostname, url.port, url.username, url.password
    except ValueError as exc:
        raise CopyStepError("dump", f"{name} does not hold a database URL") from exc
    database = urllib.parse.unquote(url.path.lstrip("/"))
    if url.scheme not in {"postgresql", "postgres"} or not (
        host and user and password and database
    ):
        raise CopyStepError(
            "dump",
            f"{name} lacks the scheme, host, user, password or database of a postgresql URL",
        )
    if host.lower() != overlay.source.host.lower():
        raise CopyStepError(
            "dump",
            f"the host in {name} is not the overlay's source host {overlay.source.host}",
        )
    libpq = {
        "PGHOST": host,
        "PGPORT": str(port or 5432),
        "PGUSER": urllib.parse.unquote(user),
        "PGPASSWORD": urllib.parse.unquote(password),
        "PGDATABASE": database,
        "PGCONNECT_TIMEOUT": "10",
    }
    sslmode = urllib.parse.parse_qs(url.query).get("sslmode")
    if sslmode:
        libpq["PGSSLMODE"] = sslmode[0]
    return libpq


def build_dump_script(overlay: ModelDailyOverlay, run_id: str) -> str:
    """The script this host runs: one exported database snapshot feeds both the manifest queries
    and the dump, so the manifest describes exactly the rows the dump holds. The connection is the libpq environment
    of the child that runs it; the script holds no login."""
    if not _RUN_ID.match(run_id):
        raise ValueError("run id is not a plain stamp")
    s, t = overlay.source, overlay.store
    psql = "psql -X -q -At -v ON_ERROR_STOP=1"
    tables = " ".join(f"-t {s.schema_name}.{name}" for name, _o, _k in LEDGER_TABLES)
    run_dir = f"{t.directory}/{run_id}"
    lines = [
        "set -euo pipefail",
        f"coproc P {{ {psql}; }}",
        'echo "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;" >&"${P[1]}"',
        'echo "SELECT pg_export_snapshot();" >&"${P[1]}"',
        'IFS= read -r -u "${P[0]}" SNAP',
    ]
    for name, order, key in LEDGER_TABLES:
        query = _newest_sql(s.schema_name, name, order, key)
        lines.append(f'echo {shlex.quote(query)} >&"${{P[1]}}"')
        lines.append('IFS= read -r -u "${P[0]}" LINE; echo "MANIFEST|$LINE"')
    lines += [
        'T="$(mktemp -d)"',
        "trap 'rm -rf \"$T\"' EXIT",
        f'send() {{ ssh -o BatchMode=yes -o ConnectTimeout=10 {shlex.quote(t.ssh_target)} "$1"; }}',
        f"remote={shlex.quote(f'mkdir -p {shlex.quote(run_dir)} && cat > {shlex.quote(run_dir + chr(47) + DUMP_NAME)}')}",
        (
            f'pg_dump -Fc -Z 6 --snapshot="$SNAP" {tables} '
            '| tee >(sha256sum | cut -d" " -f1 > "$T/sha") >(wc -c > "$T/n") '
            '| send "$remote"'
        ),
        # pg_dump of named tables leaves out the functions their triggers call; the restore needs them
        f"{psql} -c {shlex.quote(_trigger_functions_sql(s.schema_name))} "
        f"| send {shlex.quote(f'cat > {shlex.quote(run_dir + chr(47) + FUNCTIONS_NAME)}')}",
        'for i in $(seq 1 100); do [ -s "$T/sha" ] && [ -s "$T/n" ] && break; sleep 0.1; done',
        'echo "DUMP|$(cat "$T/sha")|$(tr -d " \\n" < "$T/n")"',
        'echo "COMMIT;" >&"${P[1]}"',
        'echo "\\q" >&"${P[1]}"',
        'wait "$P_PID" || true',
    ]
    return "\n".join(lines) + "\n"


def parse_dump_output(run_id: str, out: str) -> ModelDailyManifest:
    tables: list[ModelTableFacts] = []
    sha = ""
    size = 0
    for line in out.splitlines():
        parts = line.split("|", 3)
        if parts[0] == "MANIFEST" and len(parts) == 4:
            tables.append(
                ModelTableFacts(
                    table=parts[1], row_count=int(parts[2]), newest=parts[3].rstrip("|")
                )
            )
        elif parts[0] == "DUMP" and len(parts) >= 3:
            sha, size = parts[1], int(parts[2])
    if len(tables) != len(LEDGER_TABLES) or not sha or size < 1:
        raise CopyStepError(
            "dump", f"the dump script printed {len(tables)} tables, digest {sha!r}"
        )
    return ModelDailyManifest(
        run_id=run_id, tables=tuple(tables), dump_sha256=sha, dump_bytes=size
    )


class DsnDumper:
    """Cuts the dump on this host from the database the overlay's variable names, streaming it to the store host."""

    def __init__(self, overlay: ModelDailyOverlay, login: str) -> None:
        self._o = overlay
        self._login = login

    def dump(self, run_id: str) -> ModelDailyManifest:
        libpq = source_environment(self._o, self._login)
        script = build_dump_script(self._o, run_id)
        done = self._run_stdin(script, libpq)
        if done.returncode:
            raise CopyStepError(
                "dump",
                f"dump script exit {done.returncode}: {_first_line(done.stderr)}",
            )
        try:
            return parse_dump_output(run_id, done.stdout)
        except ValueError as exc:
            raise CopyStepError(
                "dump", f"the dump script output could not be read: {exc}"
            ) from exc

    def _run_stdin(
        self, script: str, libpq: Mapping[str, str]
    ) -> subprocess.CompletedProcess[str]:
        argv = ["bash", "-s"]
        # only what the three programs need: no variable of this process reaches the child but the login's own parts
        env = {"PATH": _CHILD_PATH, "LC_ALL": "C", **libpq}
        try:
            return subprocess.run(
                argv,
                input=script,
                capture_output=True,
                text=True,
                check=False,
                timeout=self._o.source.timeout_seconds,
                env=env,
            )
        except subprocess.TimeoutExpired:
            return subprocess.CompletedProcess(argv, 124, "", "timed out")
        except FileNotFoundError as exc:
            return subprocess.CompletedProcess(argv, 127, "", str(exc))


class StoreHost:
    """Reads and prunes on the store host over ssh; no file crosses this machine."""

    def __init__(self, overlay: ModelDailyOverlay, run: Runner = run_command) -> None:
        self._t = overlay.store
        self._timeout = overlay.timeout_seconds
        self._run = run

    def _must(self, command: str) -> str:
        done = self._run([*_SSH, self._t.ssh_target, command], None, self._timeout)
        if done.returncode:
            raise CopyStepError(
                "transfer", f"remote exit {done.returncode}: {_first_line(done.stderr)}"
            )
        return done.stdout

    def free_bytes(self) -> int:
        directory = shlex.quote(self._t.directory)
        out = self._must(
            f"mkdir -p {directory} && df -B1 --output=avail {directory} | tail -n 1"
        )
        try:
            return int(out.strip())
        except ValueError as exc:
            raise CopyStepError("transfer", f"free space read {out.strip()!r}") from exc

    def digest(self, run_id: str) -> tuple[str, int]:
        path = shlex.quote(f"{self._t.directory}/{run_id}/{DUMP_NAME}")
        out = self._must(
            f'echo "$(sha256sum < {path} | cut -d" " -f1) $(stat -c %s {path})"'
        ).split()
        try:
            return out[0], int(out[1])
        except (IndexError, ValueError) as exc:
            raise CopyStepError("transfer", f"digest read {out!r}") from exc

    def mark_verified(self, run_id: str) -> None:
        marker = shlex.quote(f"{self._t.directory}/{run_id}/{VERIFIED_NAME}")
        self._must(f"date -u +%Y-%m-%dT%H:%M:%SZ > {marker}")

    def newest_verified(self) -> str | None:
        """The newest run directory that holds the verified marker; a directory without it never counts."""
        directory = shlex.quote(self._t.directory)
        # an ``if``, not ``&&``: the loop's exit must not be that of an oldest run without its marker
        out = self._must(
            f"for d in $(ls -1 {directory} | sort -r); do "
            f'if [ -f {directory}/"$d"/{VERIFIED_NAME} ]; then echo "$d"; fi; done'
        )
        runs = sorted((n for n in out.split() if _RUN_ID.match(n)), reverse=True)
        return runs[0] if runs else None

    def why_none_verified(self) -> str:
        """The step the newest run stopped at, read from the files it left on the store host."""
        directory = shlex.quote(self._t.directory)
        out = self._must(
            f"if [ ! -d {directory} ]; then echo absent; exit 0; fi; "
            f"names=$(ls -1 {directory}) || exit 1; "
            "for d in $(printf '%s\\n' \"$names\" | sort); do "
            f'f=; if [ -f {directory}/"$d"/{DUMP_NAME} ]; then f=dump; fi; '
            f'if [ -f {directory}/"$d"/{FUNCTIONS_NAME} ]; then f="$f+functions"; fi; '
            'echo "$d:$f"; done'
        )
        if out.strip() == "absent":
            return "no copy directory on the store host: no daily run has reached it"
        runs = sorted(
            (run_id, held)
            for run_id, _, held in (line.partition(":") for line in out.split())
            if _RUN_ID.match(run_id)
        )
        if not runs:
            return "no run directory on the store host: no daily run has placed a dump there"
        run_id, held = runs[-1]
        step = {
            "dump+functions": "stopped at the restore, compare or marker step",
            "dump": "stopped before the trigger functions were stored",
        }.get(held, "stopped at the dump step")
        return f"run {run_id} {step}, or is still running"

    def prune(self, keep: int) -> tuple[str, ...]:
        out = self._must(f"ls -1 {shlex.quote(self._t.directory)}")
        runs = sorted(name for name in out.split() if _RUN_ID.match(name))
        doomed = runs[:-keep] if len(runs) > keep else []
        for name in doomed:
            self._must(f"rm -rf {shlex.quote(self._t.directory + '/' + name)}")
        return tuple(doomed)


class ReplicaHost:
    """Copies a stored run from the first store host to the second host and reads its digest back there.

    The bytes travel from the first store host to the second over the first host's own ssh link; none passes
    through this machine and no credential is read, passed or written.
    """

    def __init__(self, overlay: ModelDailyOverlay, run: Runner = run_command) -> None:
        self._store = overlay.store
        self._replica = overlay.replica
        self._timeout = overlay.timeout_seconds
        self._run = run

    def _on(self, host: str, command: str) -> str:
        done = self._run([*_SSH, host, command], None, self._timeout)
        if done.returncode:
            raise CopyStepError(
                "transfer",
                f"{host} exit {done.returncode}: {_first_line(done.stderr)}",
            )
        return done.stdout

    def replicate(self, run_id: str) -> tuple[str, int]:
        if not _RUN_ID.match(run_id):
            raise CopyStepError("transfer", "run id is not a plain stamp")
        src = f"{self._store.directory}/{run_id}"
        dst = f"{self._replica.directory}/{run_id}"
        free = self._on(
            self._replica.ssh_target,
            f"mkdir -p {shlex.quote(self._replica.directory)} && df -B1 --output=avail {shlex.quote(self._replica.directory)} | tail -n 1",
        )
        try:
            if int(free.strip()) < self._replica.min_free_bytes:
                raise CopyStepError(
                    "transfer",
                    f"second host has {free.strip()} bytes free, the floor is {self._replica.min_free_bytes}",
                )
        except ValueError as exc:
            raise CopyStepError(
                "transfer", f"free space read {free.strip()!r}"
            ) from exc
        for name in (DUMP_NAME, FUNCTIONS_NAME):
            send = shlex.quote(
                f"mkdir -p {shlex.quote(dst)} && cat > {shlex.quote(dst + '/' + name)}"
            )
            self._on(
                self._store.ssh_target,
                f"cat {shlex.quote(src + '/' + name)} | {shlex.join(_SSH)} "
                f"{shlex.quote(self._replica.ssh_target)} {send}",
            )
        path = shlex.quote(f"{dst}/{DUMP_NAME}")
        out = self._on(
            self._replica.ssh_target,
            f'echo "$(sha256sum < {path} | cut -d" " -f1) $(stat -c %s {path})"',
        ).split()
        try:
            digest = (out[0], int(out[1]))
        except (IndexError, ValueError) as exc:
            raise CopyStepError("transfer", f"digest read {out!r}") from exc
        self.prune()
        return digest

    def prune(self, keep: int | None = None) -> tuple[str, ...]:
        limit = keep or self._replica.keep
        out = self._on(
            self._replica.ssh_target, f"ls -1 {shlex.quote(self._replica.directory)}"
        )
        runs = sorted(n for n in out.split() if _RUN_ID.match(n))
        doomed = runs[:-limit] if len(runs) > limit else []
        for name in doomed:
            self._on(
                self._replica.ssh_target,
                f"rm -rf {shlex.quote(self._replica.directory + '/' + name)}",
            )
        return tuple(doomed)


class ScratchRestorer:
    """Restores the stored dump into a throwaway postgres container on the store host."""

    def __init__(self, overlay: ModelDailyOverlay, run: Runner = run_command) -> None:
        self._o = overlay
        self._run = run

    def _ssh(self, command: str) -> subprocess.CompletedProcess[str]:
        return self._run(
            [*_SSH, self._o.store.ssh_target, command],
            None,
            self._o.store.drill_timeout_seconds,
        )

    def _must(self, command: str) -> str:
        done = self._ssh(command)
        if done.returncode:
            raise CopyStepError(
                "drill", f"remote exit {done.returncode}: {_first_line(done.stderr)}"
            )
        return done.stdout

    def restore(self, run_id: str) -> tuple[ModelTableFacts, ...]:
        t, schema = self._o.store, self._o.source.schema_name
        eng = self._o.container_engine
        if not _RUN_ID.match(run_id):
            raise CopyStepError("drill", "run id is not a plain stamp")
        db = t.scratch_database
        run_dir = f"{t.directory}/{run_id}"
        queries = " ".join(
            "-c " + shlex.quote(_newest_sql(schema, table, order, key).rstrip(";"))
            for table, order, key in LEDGER_TABLES
        )
        if eng == KUBECTL_ENGINE and self._o.kubernetes is not None:
            return self._restore_in_cluster(run_id, run_dir, queries)
        name = f"ledger-daily-drill-{run_id}"
        psql = f"{eng} exec {name} psql -U postgres -d {db} -X -At -v ON_ERROR_STOP=1"
        start = (
            f"{eng} run -d --rm --name {name} --memory {shlex.quote(t.drill_memory_limit)} "
            f"--tmpfs /var/lib/postgresql/data -e POSTGRES_HOST_AUTH_METHOD=trust "
            f"-e POSTGRES_DB={db} -v {shlex.quote(run_dir)}:/in:ro {shlex.quote(t.drill_image)}"
        )
        wait = (
            f"for i in $(seq 1 {t.drill_timeout_seconds}); do "
            f"[ \"$({eng} logs {name} 2>&1 | grep -c 'ready to accept connections')\" -ge 2 ] && exit 0; "
            f"sleep 1; done; exit 1"
        )
        try:
            self._must(start)
            self._must(wait)
            self._must(f"{psql} -c {shlex.quote(f'create schema {schema}')}")
            self._must(
                f"{eng} exec -i {name} psql -U postgres -d {db} -X -q -v ON_ERROR_STOP=1 < "
                f"{shlex.quote(run_dir + '/' + FUNCTIONS_NAME)}"
            )
            self._must(
                f"{eng} exec {name} pg_restore -U postgres -d {db} --no-owner --no-privileges "
                f"--exit-on-error /in/{DUMP_NAME}"
            )
            return self._read_facts(self._must(f"{psql} {queries}"))
        except ValueError as exc:
            raise CopyStepError(
                "drill", f"a restore read could not be parsed: {exc}"
            ) from exc
        finally:
            self._ssh(f"{eng} rm -f {name} >/dev/null 2>&1; true")

    def _restore_in_cluster(
        self, run_id: str, run_dir: str, queries: str
    ) -> tuple[ModelTableFacts, ...]:
        """The drill through the overlay's kubectl wrapper: a throwaway postgres pod that is always deleted."""
        t, schema = self._o.store, self._o.source.schema_name
        k8s = self._o.kubernetes
        assert k8s is not None
        kube = f"{k8s.wrapper} -n {k8s.namespace}"
        name, db = f"ledger-daily-drill-{run_id.lower()}", t.scratch_database
        psql = (
            f"{kube} exec {name} -- psql -U postgres -d {db} -X -At -v ON_ERROR_STOP=1"
        )
        overrides = json.dumps(
            {
                "spec": {
                    "containers": [
                        {
                            "name": name,
                            "image": t.drill_image,
                            "resources": {
                                "limits": {
                                    "memory": _kubernetes_quantity(t.drill_memory_limit)
                                }
                            },
                        }
                    ]
                }
            },
            separators=(",", ":"),
        )
        start = (
            f"{kube} run {name} --image {shlex.quote(t.drill_image)} --restart=Never "
            f"--env POSTGRES_HOST_AUTH_METHOD=trust --env POSTGRES_DB={db} "
            f"--overrides {shlex.quote(overrides)}"
        )
        wait = (
            f"for i in $(seq 1 {t.drill_timeout_seconds}); do "
            f"[ \"$({kube} logs {name} 2>&1 | grep -c 'ready to accept connections')\" -ge 2 ] && exit 0; "
            f"sleep 1; done; exit 1"
        )
        try:
            self._must(start)
            self._must(wait)
            self._must(f"{psql} -c {shlex.quote(f'create schema {schema}')}")
            self._must(
                f"{kube} exec -i {name} -- psql -U postgres -d {db} -X -q -v ON_ERROR_STOP=1 < "
                f"{shlex.quote(run_dir + '/' + FUNCTIONS_NAME)}"
            )
            self._must(
                f"{kube} exec -i {name} -- sh -c 'cat > /tmp/{DUMP_NAME}' < "
                f"{shlex.quote(run_dir + '/' + DUMP_NAME)}"
            )
            self._must(
                f"{kube} exec {name} -- pg_restore -U postgres -d {db} --no-owner --no-privileges "
                f"--exit-on-error /tmp/{DUMP_NAME}"
            )
            return self._read_facts(self._must(f"{psql} {queries}"))
        except ValueError as exc:
            raise CopyStepError(
                "drill", f"a restore read could not be parsed: {exc}"
            ) from exc
        finally:
            self._ssh(
                f"{kube} delete pod {name} --ignore-not-found --wait=false >/dev/null 2>&1; true"
            )

    @staticmethod
    def _read_facts(out: str) -> tuple[ModelTableFacts, ...]:
        facts = []
        for line in out.splitlines():
            table, _, rest = line.partition("|")
            count, _, newest = rest.partition("|")
            facts.append(
                ModelTableFacts(table=table, row_count=int(count), newest=newest)
            )
        return tuple(facts)


class DailyReporter:
    """One STATUS row per run through the configured ledger append command; an alert carries ``alert=raised``."""

    def __init__(
        self,
        overlay: ModelDailyOverlay,
        run: Runner = run_command,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        self._r = overlay.report
        self._engine = overlay.container_engine
        self._timeout = overlay.timeout_seconds
        self._run = run
        self._environ = environ

    def row(self, result: ModelDailyResult, now: datetime) -> str:
        detail = re.sub(r"\s*\|\s*|\s+", " ", result.detail).strip()[:240]
        rows = next(
            (t.row_count for t in result.restored if t.table == "work_ledger_rows"),
            "none",
        )
        return " | ".join(
            [
                now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "STATUS",
                f"lane={self._r.lane}",
                "src=ledger-daily-snapshot",
                f"actor={self._r.actor}",
                "model=none",
                f"run={result.run_id}",
                f"outcome={result.outcome.value}",
                f"engine={self._engine}",
                f"alert={'raised' if result.alert else 'none'}",
                f"work_ledger_rows={rows}",
                f"differences={len(result.mismatches)}",
                detail,
            ]
        )

    def freshness_row(self, result: ModelFreshnessResult, now: datetime) -> str:
        detail = re.sub(r"\s*\|\s*|\s+", " ", result.detail).strip()[:240]
        per_store = ",".join(
            f"{s.store}:{s.outcome.value}:{s.newest_verified or 'none'}"
            for s in result.stores
        )
        return " | ".join(
            [
                now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "STATUS",
                f"lane={self._r.lane}",
                "src=ledger-daily-snapshot",
                f"actor={self._r.actor}",
                "model=none",
                f"run={result.newest_verified or 'none'}",
                f"outcome={result.outcome.value}",
                f"alert={'raised' if result.alert else 'none'}",
                f"age_s={result.age_seconds if result.age_seconds is not None else 'none'}",
                *([f"stores={per_store}"] if per_store else []),
                detail,
            ]
        )

    def stores_row(self, result: ModelStoreSnapshotResult, now: datetime) -> str:
        """Outcomes and counts only: a store's detail text never goes on the row."""
        per_store = ",".join(
            f"{s.store}:{s.outcome.value}:{s.tables}t:{s.rows}r" for s in result.stores
        )
        return " | ".join(
            [
                now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "STATUS",
                f"lane={self._r.lane}",
                "src=ledger-daily-snapshot",
                f"actor={self._r.actor}",
                "model=none",
                f"run={result.run_id}",
                f"outcome={'stores-verified' if result.ok else 'stores-mismatch'}",
                f"alert={'raised' if result.alert else 'none'}",
                f"stores={per_store}",
                "settings store and key store copies",
            ]
        )

    def report_stores(self, result: ModelStoreSnapshotResult) -> None:
        self._append(self.stores_row(result, datetime.now(UTC)))

    def report_freshness(self, result: ModelFreshnessResult) -> None:
        self._append(self.freshness_row(result, datetime.now(UTC)))

    def report(self, result: ModelDailyResult) -> None:
        self._append(self.row(result, datetime.now(UTC)))

    def _append(self, row: str) -> None:
        done = self._run(
            [*map(expand_home, self._r.append_argv), row],
            self._environ,
            self._timeout,
        )
        if done.returncode:
            raise CopyStepError(
                "report",
                f"the ledger append exited {done.returncode}: {_first_line(done.stderr)}",
            )
