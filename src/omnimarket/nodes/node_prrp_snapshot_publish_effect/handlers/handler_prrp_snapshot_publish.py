# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read the gate's Actions-variables snapshot per registry repository; put it on every lab host.

The private-repo-runner-placement gate refuses a lab host's workflow edit when it cannot read
repository visibility or the organisation and repository Actions variables, and a lab host cannot
(HTTP 403; its GitHub reads are refused). The gate accepts a dated snapshot instead
(``PRRP_VARIABLES_SNAPSHOT``), written by ``--write-variables-snapshot`` from a host whose
credential can read them. That flag writes ONE repository's facts, and a lab host reads ONE file, so
this handler reads each registry repository live, merges the answers into one file dated by its
oldest read, and copies the file to each available host supplied by the caller.

Complete or nothing: a repository the gate could not read fails the run before any file is written,
so a host never holds a partial snapshot (the gate would refuse it anyway as silent about a
repository). A host that could not be reached, or whose copy did not read back byte-identical, fails
the run, but the other hosts still get the file. The heartbeat is written only when every available
host holds the file, so its age is the age of the last complete run; every failure writes
``failure.json`` and is returned for the CLI to print as an ALARM.

Every host that takes lanes receives the file (OMN-23219). A handler built with a lab host table
reader adds each row of that table that takes lanes (not a contributor's machine, not a launcher,
``cap`` not 0) to the hosts the request names; a host the request names keeps the request's row. An
unavailable row is reported ``skipped`` with the table's reason. A table that cannot be read fails the
run after the named hosts still receive the file: a publisher that fell back to its short list without
saying so left h053 and h051 without a snapshot, and the runner-placement hook refused every private
workflow commit a lane made there (hook-preflight exit 3).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import yaml

from omnimarket.models.overlay_documents.model_prrp_variables_snapshot_overlay import (
    trim_scope,
)
from omnimarket.models.overlay_keys.model_overlay_documents import (
    ModelLabHostRow,
    ModelLabHostsTable,
)

from ..models import (
    ModelPrrpSnapshotHost,
    ModelPrrpSnapshotHostOutcome,
    ModelPrrpSnapshotPublishRequest,
    ModelPrrpSnapshotPublishResult,
)

SNAPSHOT_SCHEMA = 1
HEARTBEAT = "heartbeat.json"
FAILURE = "failure.json"
_STAMP = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
_SSH_OPTIONS = (
    "-o",
    "BatchMode=yes",
    "-o",
    "ConnectTimeout=10",
    "-o",
    "ServerAliveInterval=15",
)
# ssh's own exit status for a connection it could not make (not the remote command's).
_SSH_CONNECT_FAILED = 255


def _registry_slugs(repos_file: Path) -> list[str]:
    document = yaml.safe_load(repos_file.read_text(encoding="utf-8")) or {}
    slugs: list[str] = []
    for row in document.get("repositories") or []:
        slug = row.get("repo") if isinstance(row, dict) else None
        if isinstance(slug, str) and slug not in slugs:
            slugs.append(slug)
    if not slugs:
        raise ValueError(f"{repos_file} lists no repositories")
    return slugs


def _read_one(
    request: ModelPrrpSnapshotPublishRequest, slug: str, scratch: Path, index: int
) -> dict[str, Any]:
    target = scratch / f"{index}.json"
    try:
        done = subprocess.run(
            [
                str(request.python),
                str(request.gate_script),
                "--repo",
                slug,
                "--write-variables-snapshot",
                str(target),
            ],
            capture_output=True,
            text=True,
            timeout=request.gate_timeout_seconds,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ValueError(f"{slug}: the gate did not run ({error})") from error
    if done.returncode:
        raise ValueError(
            f"{slug}: the gate exited {done.returncode}: {done.stderr.strip()[:300]}"
        )
    try:
        body = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ValueError(
            f"{slug}: the gate wrote no readable snapshot ({error})"
        ) from error
    stamp = body.get("captured_at") if isinstance(body, dict) else None
    if (
        body.get("schema") != SNAPSHOT_SCHEMA
        or not isinstance(stamp, str)
        or not _STAMP.match(stamp)
        or not isinstance(body.get("visibility"), dict)
        or not isinstance(body.get("scopes"), dict)
    ):
        raise ValueError(f"{slug}: the gate wrote a snapshot of an unknown shape")
    if slug not in body["visibility"]:
        raise ValueError(f"{slug}: the snapshot does not record its visibility")
    return dict(body)


def merge_snapshots(pieces: list[dict[str, Any]]) -> dict[str, Any]:
    """One snapshot holding every piece's facts, dated by the oldest read."""
    visibility: dict[str, str] = {}
    scopes: dict[str, dict[str, str]] = {}
    for piece in pieces:
        visibility.update(piece["visibility"])
        scopes.update(piece["scopes"])
    return {
        "schema": SNAPSHOT_SCHEMA,
        "captured_at": min(piece["captured_at"] for piece in pieces),
        "visibility": visibility,
        "scopes": scopes,
    }


def _write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    scratch = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    scratch.write_bytes(data)
    scratch.replace(path)


_REMOTE_WRITE = (
    'set -eu; dest="$HOME"/{rel}; dir=$(dirname "$dest"); mkdir -p "$dir"; '
    'tmp="$dir/.$(basename "$dest").$$.tmp"; trap \'rm -f "$tmp"\' EXIT; '
    'cat > "$tmp"; mv -f "$tmp" "$dest"'
)
_REMOTE_READ = 'cat "$HOME"/{rel}'


def _routes(host: ModelPrrpSnapshotHost) -> list[tuple[str, tuple[str, ...]]]:
    """Each ssh destination of the row with the options that carry its jump host and key.

    ``target`` first, then each fallback in order; a fallback takes its own ``fallback_*`` cell, else
    the row's. The key is offered only when its file exists on this host, as the launcher does.
    """
    rows = [(host.target, host.ssh_user, host.proxy_jump, host.ssh_identity)] + [
        (
            name,
            host.fallback_ssh_user or host.ssh_user,
            host.fallback_proxy_jump or host.proxy_jump,
            host.fallback_ssh_identity or host.ssh_identity,
        )
        for name in host.fallback_targets
    ]
    routes: list[tuple[str, tuple[str, ...]]] = []
    for name, user, jump, identity in rows:
        key = Path(identity).expanduser() if identity else None
        options = (
            *(("-J", jump) if jump else ()),
            *(("-i", str(key)) if key is not None and key.is_file() else ()),
        )
        routes.append((f"{user}@{name}" if user else name, options))
    return routes


def _send_one(
    request: ModelPrrpSnapshotPublishRequest,
    destination: str,
    options: tuple[str, ...],
    data: bytes,
) -> tuple[str, bool]:
    """Copy the file to one ssh destination and read it back: the problem, and whether ssh never connected."""
    rel = shlex.quote(request.destination)
    for body, stdin in (
        (_REMOTE_WRITE.format(rel=rel), data),
        (_REMOTE_READ.format(rel=rel), None),
    ):
        try:
            done = subprocess.run(
                [request.ssh_program, *_SSH_OPTIONS, *options, destination, body],
                input=stdin,
                capture_output=True,
                timeout=request.ssh_timeout_seconds,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            return f"ssh to {destination} did not complete ({error})", True
        if done.returncode:
            return (
                f"ssh to {destination} exited {done.returncode}: "
                f"{done.stderr.decode(errors='replace').strip()[:300]}",
                done.returncode == _SSH_CONNECT_FAILED,
            )
        if stdin is None and done.stdout != data:
            return (
                f"the copy on {destination} did not read back identical to what was sent",
                False,
            )
    return "", False


def _send(
    request: ModelPrrpSnapshotPublishRequest, host: ModelPrrpSnapshotHost, data: bytes
) -> str:
    """Copy the file to one remote host over the lab's ssh transport and read it back.

    A destination ssh could not connect to hands over to the row's next fallback; a copy that
    connected and failed, or did not read back identical, is the host's failure as it stands.
    """
    problems: list[str] = []
    for destination, options in _routes(host):
        problem, unreachable = _send_one(request, destination, options, data)
        if not problem:
            return ""
        problems.append(problem)
        if not unreachable:
            break
    return "; ".join(problems)


def takes_lanes(row: ModelLabHostRow) -> bool:
    """Whether the lab host table places lanes on this row, by the table's own columns."""
    return not row.contributor and "launcher" not in (row.roles or ()) and row.cap != 0


def lane_hosts(table: ModelLabHostsTable) -> tuple[ModelPrrpSnapshotHost, ...]:
    """One publisher host per table row that takes lanes, in table order."""
    return tuple(
        ModelPrrpSnapshotHost(
            name=row.name,
            target=row.target,
            local=row.local,
            available=row.available,
            unavailable_reason=row.unavailable_reason or "",
            fallback_targets=tuple(row.fallback_targets),
            ssh_user=row.ssh_user,
            proxy_jump=row.proxy_jump,
            ssh_identity=row.ssh_identity,
            fallback_ssh_user=row.fallback_ssh_user,
            fallback_proxy_jump=row.fallback_proxy_jump,
            fallback_ssh_identity=row.fallback_ssh_identity,
        )
        for row in table.hosts
        if takes_lanes(row)
    )


def merge_hosts(
    declared: tuple[ModelPrrpSnapshotHost, ...],
    from_table: tuple[ModelPrrpSnapshotHost, ...],
) -> tuple[ModelPrrpSnapshotHost, ...]:
    """The declared hosts as given, then each table host whose name and target the caller did not name."""
    names = {host.name for host in declared}
    targets = {host.target for host in declared}
    extra = tuple(
        host
        for host in from_table
        if host.name not in names and host.target not in targets
    )
    return (*declared, *extra)


def store_document(merged: dict[str, Any]) -> dict[str, Any]:
    """The merged snapshot trimmed for the settings store: runner label variables only, no other variable."""
    return {
        "schema": merged["schema"],
        "captured_at": merged["captured_at"],
        "visibility": merged["visibility"],
        "scopes": {
            scope: trim_scope(variables)
            for scope, variables in merged["scopes"].items()
        },
    }


class HandlerPrrpSnapshotPublish:
    """Publish the merged snapshot; ``read_lab_table`` None publishes to the request's hosts only.

    ``write_store`` takes the trimmed document and returns the problem text, empty when the settings store holds it.
    """

    def __init__(
        self,
        read_lab_table: Callable[[], ModelLabHostsTable] | None = None,
        write_store: Callable[[dict[str, Any]], str] | None = None,
    ) -> None:
        self._read_lab_table = read_lab_table
        self._write_store = write_store

    def _hosts(
        self, request: ModelPrrpSnapshotPublishRequest
    ) -> tuple[tuple[ModelPrrpSnapshotHost, ...], list[str]]:
        if self._read_lab_table is None:
            return request.hosts, []
        try:
            table = self._read_lab_table()
        except Exception as error:  # the overlay reader raises its own typed errors; none may end the run
            return request.hosts, [
                f"the lab host table could not be read, so only the named hosts are covered ({error})"
            ]
        return merge_hosts(request.hosts, lane_hosts(table)), []

    def handle(
        self, request: ModelPrrpSnapshotPublishRequest
    ) -> ModelPrrpSnapshotPublishResult:
        hosts, host_problems = self._hosts(request)
        failures: list[str] = []
        outcomes: list[ModelPrrpSnapshotHostOutcome] = []
        captured_at: str | None = None
        repos = 0
        store: Literal["written", "failed", "not-configured"] = "not-configured"
        try:
            slugs = _registry_slugs(request.repos_file)
        except (OSError, ValueError, yaml.YAMLError) as error:
            failures.append(str(error))
            slugs = []
        with tempfile.TemporaryDirectory(prefix="prrp-snapshot-") as scratch_name:
            pieces: list[dict[str, Any]] = []
            for index, slug in enumerate(slugs):
                try:
                    pieces.append(_read_one(request, slug, Path(scratch_name), index))
                except ValueError as error:
                    failures.append(str(error))
            if pieces and not failures:
                merged = merge_snapshots(pieces)
                captured_at, repos = merged["captured_at"], len(slugs)
                data = (json.dumps(merged, indent=2, sort_keys=True) + "\n").encode()
                if self._write_store is not None:
                    problem = self._write_store(store_document(merged))
                    store = "failed" if problem else "written"
                    if problem:
                        failures.append(f"settings store: {problem}")
                for host in hosts:
                    if not host.available:
                        outcomes.append(
                            ModelPrrpSnapshotHostOutcome(
                                host=host.name,
                                status="skipped",
                                detail=host.unavailable_reason,
                            )
                        )
                        continue
                    if host.local:
                        try:
                            _write_atomic(request.home / request.destination, data)
                            problem = ""
                        except OSError as error:
                            problem = f"local write failed ({error})"
                    else:
                        problem = _send(request, host, data)
                    if problem:
                        failures.append(f"{host.name}: {problem}")
                    outcomes.append(
                        ModelPrrpSnapshotHostOutcome(
                            host=host.name,
                            status="failed" if problem else "written",
                            detail=problem,
                        )
                    )
        failures[:0] = (
            host_problems  # a host list that could not be chosen fails the run too
        )
        now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        request.state_dir.mkdir(parents=True, exist_ok=True)
        if failures:
            _write_atomic(
                request.state_dir / FAILURE,
                (
                    json.dumps({"at": now, "failures": failures}, indent=2) + "\n"
                ).encode(),
            )
        else:
            _write_atomic(
                request.state_dir / HEARTBEAT,
                (
                    json.dumps(
                        {
                            "at": now,
                            "captured_at": captured_at,
                            "repos": repos,
                            "hosts": {o.host: o.status for o in outcomes},
                        },
                        indent=2,
                    )
                    + "\n"
                ).encode(),
            )
            (request.state_dir / FAILURE).unlink(missing_ok=True)
        return ModelPrrpSnapshotPublishResult(
            exit_code=1 if failures else 0,
            captured_at=captured_at,
            repos=repos,
            hosts=tuple(outcomes),
            failures=tuple(failures),
            store=store,
        )


def publish_main(argv: Sequence[str], handler: HandlerPrrpSnapshotPublish) -> int:
    """The timer's command: publish once, print one summary line, an ALARM on failure."""
    parser = argparse.ArgumentParser(prog="onex-prrp-snapshot-publish")
    parser.add_argument("--gate-script", type=Path, required=True)
    parser.add_argument("--repos-file", type=Path, required=True)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--home", type=Path, required=True)
    parser.add_argument("--destination", required=True)
    parser.add_argument("--ssh-program", default="ssh")
    args = parser.parse_args(argv)
    result = handler.handle(
        ModelPrrpSnapshotPublishRequest(
            gate_script=args.gate_script,
            repos_file=args.repos_file,
            hosts=(),
            state_dir=args.state_dir,
            home=args.home,
            destination=args.destination,
            python=Path(sys.executable),
            ssh_program=args.ssh_program,
        )
    )
    statuses = " ".join(f"{outcome.host}={outcome.status}" for outcome in result.hosts)
    if result.exit_code == 0:
        sys.stdout.write(
            f"prrp_variables_snapshot: OK captured_at={result.captured_at} "
            f"repos={result.repos} store={result.store} {statuses}\n"
        )
        return 0
    sys.stderr.write(
        f"ALARM prrp_variables_snapshot: FAILED, lab hosts keep their previous snapshot and the "
        f"gate refuses it after 24h: {statuses or 'no host reached'}\n"
    )
    for failure in result.failures:
        sys.stderr.write(f"ALARM prrp_variables_snapshot: {failure}\n")
    return result.exit_code
