# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Aggregate contract ACL declarations and reconcile them with the broker."""

from __future__ import annotations

import os
import re
import shlex
import subprocess
import tempfile
from collections.abc import Callable, Mapping, Sequence
from importlib import resources
from pathlib import Path
from typing import Any

import yaml

from omnimarket.handlers.node_overlay_reader import (
    OVERLAY_FILE_NAME,
    OVERLAY_ROOTS_ENV,
    NodeOverlayNotFoundError,
)
from omnimarket.models.broker_acl import (
    EnumAclResourceType,
    EnumBrokerAclFindingCode,
    ModelBrokerAclDeriveRequest,
    ModelBrokerAclRow,
    ModelBrokerAclWriteMove,
)
from omnimarket.models.broker_acl_reconcile import (
    ModelBrokerAclReconcileRequest,
    ModelBrokerAclReconcileResult,
)
from omnimarket.nodes.node_broker_acl_overlay_render_compute.handlers.handler_broker_acl_derive import (
    HandlerBrokerAclDerive,
)
from omnimarket.nodes.node_broker_acl_overlay_render_compute.overlay import (
    load_principals_overlay,
    load_scope_overlay,
)
from omnimarket.nodes.node_broker_acl_reconcile_effect.handlers import driver_broker_acl
from omnimarket.nodes.node_broker_acl_reconcile_effect.handlers.contract_topics import (
    load_topic_uses,
    load_write_moves,
)

_NODE = "node_broker_acl_reconcile_effect"
_RENDER_NODE = "node_broker_acl_overlay_render_compute"
_REPORT = re.compile(r"declared=(\d+) live=(\d+) missing=(\d+) undeclared=(\d+)")

Runner = Callable[[Sequence[str], float], "subprocess.CompletedProcess[str]"]
LiveReader = Callable[[], frozenset[driver_broker_acl.AclGrant]]


def contract() -> dict[str, Any]:
    text = (
        resources.files(f"omnimarket.nodes.{_NODE}")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    loaded = yaml.safe_load(text)
    if not isinstance(loaded, dict):
        raise ValueError("contract must be a mapping")
    return loaded


def declared_grants(declaration: Mapping[str, Any]) -> list[dict[str, str]]:
    """Every declared grant row as a flat mapping with its principal."""
    rows: list[dict[str, str]] = []
    for principal in declaration["principals"]:
        for grant in principal["grants"]:
            rows.append({"principal": principal["principal"], **grant})
    return rows


_PLACEHOLDER = re.compile(r"\$\{([A-Z0-9_]+)\}")


def render_declaration(
    declaration: Mapping[str, Any], environ: Mapping[str, str]
) -> dict[str, Any]:
    """The declaration with every ``${NAME}`` cell filled from ``environ``; an unset name raises."""
    missing: list[str] = []

    def fill(value: Any) -> Any:
        if isinstance(value, str):

            def one(match: re.Match[str]) -> str:
                found = environ.get(match.group(1), "")
                if not found:
                    missing.append(match.group(1))
                return found

            return _PLACEHOLDER.sub(one, value)
        if isinstance(value, list):
            return [fill(item) for item in value]
        if isinstance(value, dict):
            return {key: fill(item) for key, item in value.items()}
        return value

    rendered: dict[str, Any] = fill(dict(declaration))
    if missing:
        raise ValueError(f"unset: {', '.join(sorted(set(missing)))}")
    return rendered


def _grant_blocks(nodes_root: Path | None = None) -> list[tuple[str, object]]:
    """This node's declaration principals and every packaged node's broker_acl_grants block."""
    root = (
        nodes_root
        if nodes_root is not None
        else Path(str(resources.files("omnimarket.nodes")))
    )
    own_path = resources.files(f"omnimarket.nodes.{_NODE}").joinpath("contract.yaml")
    blocks: list[tuple[str, object]] = [
        (str(own_path), contract()["broker_acl_declaration"]["principals"])
    ]
    for path in sorted(root.rglob("contract.yaml")):
        try:
            loaded = yaml.load(
                path.read_text(encoding="utf-8"),
                Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader),
            )
            if not isinstance(loaded, dict):
                raise ValueError("contract must be a mapping")
            if "broker_acl_grants" in loaded:
                blocks.append((str(path), loaded["broker_acl_grants"]))
        except (ValueError, OSError, yaml.YAMLError) as error:
            raise ValueError(f"{path}: {error}") from error
    return blocks


def aggregate_declared_grants(nodes_root: Path | None = None) -> list[dict[str, str]]:
    """Merge this node's declaration with grant blocks from every packaged node.

    Malformed declarations fail closed and identify the contract to fix. Duplicate
    rows collapse before sorting by principal, resource type, pattern, name and operation.
    """
    keys = ("principal", "resource_type", "pattern", "name", "operation")
    rows: set[tuple[str, ...]] = set()
    for source, block in _grant_blocks(nodes_root):
        try:
            # Placeholder principals are checked again as concrete identities after rendering.
            checked = render_declaration(
                {"principals": block},
                dict.fromkeys(
                    _PLACEHOLDER.findall(yaml.safe_dump(block)), "User:placeholder"
                ),
            )
            driver_broker_acl.load_principals(checked["principals"])
            for row in declared_grants({"principals": block}):
                rows.add(tuple(row[key] for key in keys))
        except (ValueError, TypeError, KeyError) as error:
            raise ValueError(f"{source}: {error}") from error
    return [dict(zip(keys, row, strict=True)) for row in sorted(rows)]


def demanded_placeholders(nodes_root: Path | None = None) -> frozenset[str]:
    """The ${NAME} names the node demands: its own declaration principals and every grant block."""
    names: set[str] = set()
    for _source, block in _grant_blocks(nodes_root):
        names.update(_PLACEHOLDER.findall(yaml.safe_dump(block)))
    return frozenset(names)


def broker_declaration(
    loaded: Mapping[str, Any], environ: Mapping[str, str]
) -> dict[str, Any]:
    """The contract's declaration, with the broker target the principals overlay names in place of the declared one."""
    declaration = dict(loaded["broker_acl_declaration"])
    scope = loaded["broker_acl_reconcile"].get("derive_principals_scope")
    if scope:
        try:
            overlay = load_principals_overlay(scope, environ)
        except NodeOverlayNotFoundError:
            return declaration
        if overlay.broker_kubernetes is not None:
            declaration["broker_kubernetes"] = overlay.broker_kubernetes.model_dump()
    return declaration


def derived_grants(
    settings: Mapping[str, Any],
    declared: Sequence[Mapping[str, str]],
    environ: Mapping[str, str],
    node: str | None = None,
) -> tuple[list[dict[str, str]], int]:
    """The rows the contracts' topics need for the declared principals, and how many topics still have no row.

    No principals overlay (the setting is absent or the file is not found) derives nothing, so a deployment that does not
    declare principals applies exactly what it applied before. A derivation the apply tool would refuse raises.
    With a node (the readiness check) an absent overlay raises instead: no answer is never read as ready.
    """
    scope = settings.get("derive_principals_scope")
    if not scope:
        if node is not None:
            raise ValueError("no principals overlay scope is configured")
        return [], 0
    try:
        principals = load_principals_overlay(scope, environ)
    except NodeOverlayNotFoundError:
        if node is not None:
            raise ValueError(f"no principals overlay found for scope {scope}") from None
        return [], 0
    result = HandlerBrokerAclDerive().handle(
        ModelBrokerAclDeriveRequest(
            scope=scope,
            topic_uses=load_topic_uses(),
            principals=principals,
            only_node=node,
            declared_rows=tuple(
                ModelBrokerAclRow(**row)
                for row in declared
                if row["resource_type"] == EnumAclResourceType.TOPIC.value
            ),
        )
    )
    refusing = sorted(
        {
            finding.code.value
            for finding in result.findings
            if finding.code != EnumBrokerAclFindingCode.TOPIC_WITHOUT_ROW
        }
    )
    if refusing:
        raise ValueError(f"derived rows refused: {', '.join(refusing)}")
    return [
        {
            "principal": row.principal,
            "resource_type": row.resource_type.value,
            "pattern": row.pattern.value,
            "name": row.name,
            "operation": row.operation.value,
        }
        for row in result.rows
    ], len(result.uncovered_topics)


def fill_source(
    settings: Mapping[str, Any], environ: Mapping[str, str]
) -> Mapping[str, str]:
    """The source for ${NAME} fills: the overlay's placeholder_fills when it is found, else the environment.

    Under either sits the contract's unassigned_placeholder_logins, which only fills a name the source leaves unset.
    """
    unassigned = settings.get("unassigned_placeholder_logins") or {}
    scope = settings.get("derive_principals_scope")
    if not scope:
        return {**unassigned, **environ}
    try:
        overlay = load_principals_overlay(scope, environ)
    except NodeOverlayNotFoundError:
        return {**unassigned, **environ}
    return {**unassigned, **overlay.placeholder_fills()}


def scope_overlay_rows(
    settings: Mapping[str, Any], environ: Mapping[str, str]
) -> list[dict[str, str]]:
    """Every row the scoped overlays declare, so a reconcile removes no row any declaration holds.

    Every root in ONEX_SKILL_OVERLAY_ROOTS contributes its scope directories named with the
    contract's prefix (the first root holding a scope wins, so each scope is read once). A
    scope that cannot be loaded fails the whole read -- fail closed: never guess what is
    declared -- and with no overlay roots configured nothing may be removed at all.
    """
    prefix = settings["reconcile_scope"]["declared_overlay_scope_prefix"]
    roots = [
        root for root in environ.get(OVERLAY_ROOTS_ENV, "").split(os.pathsep) if root
    ]
    if not roots:
        raise ValueError("no overlay roots are configured")
    scopes: set[str] = set()
    for root in roots:
        scopes.update(
            path.name
            for path in Path(root).iterdir()
            if path.name.startswith(prefix) and (path / OVERLAY_FILE_NAME).is_file()
        )
    rows: list[dict[str, str]] = []
    for scope in sorted(scopes):
        try:
            overlay = load_scope_overlay(scope, environ)
        except ValueError as error:
            raise ValueError(f"scope overlay {scope}: {error}") from None
        for principal in overlay.principals:
            rows.extend(
                {
                    "principal": principal.principal,
                    "resource_type": grant.resource_type.value,
                    "pattern": grant.pattern.value,
                    "name": grant.name,
                    "operation": grant.operation.value,
                }
                for grant in principal.grants
            )
    return rows


def managed_logins(
    settings: Mapping[str, Any], environ: Mapping[str, str]
) -> frozenset[str]:
    """Every login the principals overlay declares: the node's own logins, and only theirs.

    Each single principal's login plus every login of every role. A missing overlay refuses,
    exactly as derived_grants does with a node: without the logins named, nothing may be removed.
    """
    scope = settings.get("derive_principals_scope")
    if not scope:
        raise ValueError("no principals overlay scope is configured")
    try:
        overlay = load_principals_overlay(scope, environ)
    except NodeOverlayNotFoundError:
        raise ValueError(f"no principals overlay found for scope {scope}") from None
    return frozenset(
        {principal.principal for principal in overlay.principals}
        | {login for role in overlay.roles for login in role.principals}
    )


def declared_write_moves() -> tuple[ModelBrokerAclWriteMove, ...]:
    """Every packaged node's declared moves; a move onto a write node's terminal topic would let a lab login forge an answer."""
    moves = load_write_moves()
    render = yaml.safe_load(
        resources.files(f"omnimarket.nodes.{_RENDER_NODE}")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    terminals = set(render["config"]["scm_terminal_topics"])
    for move in moves:
        if move.to_topic in terminals:
            raise ValueError(
                f"{move.node}: a moved write onto {move.to_topic} is refused"
            )
    return moves


def _with_moved_rows(
    grants: list[driver_broker_acl.AclGrant],
    connection: driver_broker_acl.AclConnection,
    runner: driver_broker_acl.RemoteRunner,
) -> tuple[list[driver_broker_acl.AclGrant], frozenset[driver_broker_acl.AclGrant]]:
    """The grants plus the rows the declared moves owe, and the live rows on either side of a move.

    The second set is what a reconcile must keep: removing the old row would forget who held the write, and removing the
    new one would take back what the move gave. With no declared move the broker is not read.
    """
    moves = declared_write_moves()
    if not moves:
        return grants, frozenset()
    live = driver_broker_acl.list_live(connection, runner)
    owed = driver_broker_acl.moved_write_rows(moves, live)
    topics = {topic for move in moves for topic in (move.from_topic, move.to_topic)}
    kept = frozenset(
        row
        for row in live
        if row.resource_type == "TOPIC"
        and row.pattern == "LITERAL"
        and row.name in topics
        and row.operation in driver_broker_acl.MOVED_OPERATIONS
        and row.principal.startswith("User:")
        and row.principal != "User:*"
    )
    return sorted({*grants, *owed}), kept


def _run(argv: Sequence[str], timeout: float) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        list(argv), capture_output=True, text=True, timeout=timeout, check=False
    )


class HandlerBrokerAclReconcile:
    def __init__(
        self,
        runner: Runner = _run,
        environ: Mapping[str, str] | None = None,
        remote_runner: driver_broker_acl.RemoteRunner | None = None,
        on_broker_host: bool = False,
        live_reader: LiveReader | None = None,
    ) -> None:
        self._runner = runner
        self._remote_runner = remote_runner
        self._environ = os.environ if environ is None else environ
        # The unit on the broker host (OMN-24005): the runner is local, so no ssh target and no command override apply.
        self._on_broker_host = on_broker_host
        # The read-only check (OMN-24005 AC6): the broker's rows come from this reader and no script is built.
        self._live_reader = live_reader

    def handle(
        self, request: ModelBrokerAclReconcileRequest
    ) -> ModelBrokerAclReconcileResult:
        loaded = contract()
        settings = loaded["broker_acl_reconcile"]
        if self._live_reader is not None:
            return self._read_only_check(request, loaded, self._live_reader)
        target = (
            "broker"
            if self._on_broker_host
            else self._environ.get(settings["ssh_target_env"], "")
        )
        if not target:
            return ModelBrokerAclReconcileResult(
                mode=request.mode,
                exit_code=2,
                error=f"{settings['ssh_target_env']} is not set",
            )
        # The program comes only from operator configuration; a bus request never
        # carries an argv. Without configured command, the packaged driver runs.
        command = (
            []
            if self._on_broker_host
            else shlex.split(self._environ.get(settings["reconcile_command_env"], ""))
        )
        if request.mode == "ready_check":
            if command:
                return ModelBrokerAclReconcileResult(
                    mode=request.mode,
                    exit_code=2,
                    error="ready_check reads through the packaged driver only",
                )
            return self._ready_check(request, loaded, target)
        if request.mode == "reconcile" and command:
            return ModelBrokerAclReconcileResult(
                mode=request.mode,
                exit_code=2,
                error="reconcile runs through the packaged driver only",
            )
        if not command:
            # A dry run that names the topics it may remove plans a reconcile; a plain dry run reads no removal scope
            # and, with no overlay configured, still derives and applies what it did before.
            if request.mode == "reconcile" or request.remove_names:
                return self._reconcile_driver(request, loaded, target)
            return self._apply_driver(request, loaded, target)
        try:
            rendered = render_declaration(
                loaded["broker_acl_declaration"],
                fill_source(settings, self._environ),
            )
        except ValueError as error:
            return ModelBrokerAclReconcileResult(
                mode=request.mode, exit_code=2, error=str(error)
            )
        with tempfile.TemporaryDirectory() as scratch:
            declaration_path = Path(scratch) / "declaration.yaml"
            declaration_path.write_text(
                yaml.safe_dump(rendered, sort_keys=False),
                encoding="utf-8",
            )
            argv = [
                *command,
                "--declaration",
                str(declaration_path),
                "--ssh-target",
                target,
                "apply",
            ]
            if request.mode == "dry_run":
                argv.append("--dry-run")
            try:
                completed = self._runner(argv, float(settings["timeout_seconds"]))
            except (OSError, subprocess.TimeoutExpired) as error:
                return ModelBrokerAclReconcileResult(
                    mode=request.mode, exit_code=2, error=str(error)
                )
        return self._result(request, completed)

    def _read_only_check(
        self,
        request: ModelBrokerAclReconcileRequest,
        loaded: Mapping[str, Any],
        live_reader: LiveReader,
    ) -> ModelBrokerAclReconcileResult:
        """Name each declared, derived or moved-write row the broker lacks. It creates and removes nothing."""
        if request.mode != "dry_run":
            return ModelBrokerAclReconcileResult(
                mode=request.mode,
                exit_code=2,
                error="the read-only check creates and removes nothing: mode must be dry_run",
            )
        try:
            # No script is built from this connection, so its SSH target cell is never used.
            connection, grants, _, derived, uncovered = self._prepare(loaded, "broker")
            live = live_reader()
            owed = driver_broker_acl.moved_write_rows(declared_write_moves(), live)
            missing, lines = driver_broker_acl.compare(
                frozenset(grants) | owed, live, connection.lane
            )
            completed = subprocess.CompletedProcess(
                [], int(bool(missing)), "\n".join(lines) + "\n", ""
            )
            return self._result(request, completed).model_copy(
                update={"derived": derived, "uncovered_topics": uncovered}
            )
        except (ValueError, OSError, RuntimeError) as error:
            return ModelBrokerAclReconcileResult(
                mode=request.mode, exit_code=2, error=str(error)
            )

    def _ready_check(
        self,
        request: ModelBrokerAclReconcileRequest,
        loaded: Mapping[str, Any],
        target: str,
    ) -> ModelBrokerAclReconcileResult:
        """Does the broker hold every row derived for one node? Reads only; a row it lacks is named in missing_rows."""
        try:
            settings = loaded["broker_acl_reconcile"]
            derived, _ = derived_grants(settings, [], self._environ, node=request.node)
            if request.principal is not None:
                derived = [
                    row for row in derived if row["principal"] == request.principal
                ]
                if not derived:
                    raise ValueError(
                        f"{request.node} derives no rows for {request.principal}"
                    )
            declaration = broker_declaration(loaded, self._environ)
            declaration.pop("principals", None)
            keys = ("principal", "resource_type", "pattern", "name", "operation")
            declaration["rows"] = [
                dict(zip(keys, tuple(row[k] for k in keys), strict=True))
                for row in derived
            ]
            timeout = float(settings["timeout_seconds"])
            connection = driver_broker_acl.AclConnection.from_mapping(
                declaration, target, timeout
            )
            grants = [driver_broker_acl.AclGrant(**row) for row in declaration["rows"]]

            def run_remote(ssh_target: str, script: str) -> str:
                return driver_broker_acl.run_remote(ssh_target, script, timeout=timeout)

            output = driver_broker_acl.apply(
                grants, connection, "dry_run", self._remote_runner or run_remote
            )
            reports = _REPORT.findall(output)
            if not reports:
                return ModelBrokerAclReconcileResult(
                    mode=request.mode,
                    exit_code=2,
                    error="the broker listing could not be read",
                    output=output,
                )
            missing = int(reports[-1][2])
            missing_rows = tuple(
                line.removeprefix("MISSING ")
                for line in output.splitlines()
                if line.startswith("MISSING ")
            )
            return ModelBrokerAclReconcileResult(
                mode=request.mode,
                exit_code=int(missing > 0),
                declared=int(reports[-1][0]),
                live=int(reports[-1][1]),
                missing=missing,
                undeclared=int(reports[-1][3]),
                missing_rows=missing_rows,
                derived=len(derived),
                ready=missing == 0,
                output=output,
            )
        except (ValueError, OSError, RuntimeError, subprocess.TimeoutExpired) as error:
            return ModelBrokerAclReconcileResult(
                mode=request.mode, exit_code=2, error=str(error)
            )

    def _prepare(
        self, loaded: Mapping[str, Any], target: str
    ) -> tuple[
        driver_broker_acl.AclConnection,
        list[driver_broker_acl.AclGrant],
        driver_broker_acl.RemoteRunner,
        int,
        int,
    ]:
        """The aggregated declared and derived rows as a validated connection, grants and runner."""
        declaration = broker_declaration(loaded, self._environ)
        declared = aggregate_declared_grants()
        derived, uncovered = derived_grants(
            loaded["broker_acl_reconcile"], declared, self._environ
        )
        keys = ("principal", "resource_type", "pattern", "name", "operation")
        declaration["rows"] = [
            dict(zip(keys, row, strict=True))
            for row in sorted(
                {tuple(row[key] for key in keys) for row in (*declared, *derived)}
            )
        ]
        rendered = render_declaration(
            declaration,
            fill_source(loaded["broker_acl_reconcile"], self._environ),
        )
        timeout = float(loaded["broker_acl_reconcile"]["timeout_seconds"])
        connection = driver_broker_acl.AclConnection.from_mapping(
            rendered, target, timeout
        )
        grants = [driver_broker_acl.AclGrant(**row) for row in rendered["rows"]]

        def run_remote(ssh_target: str, script: str) -> str:
            return driver_broker_acl.run_remote(ssh_target, script, timeout=timeout)

        return (
            connection,
            grants,
            self._remote_runner or run_remote,
            len(derived),
            uncovered,
        )

    def _apply_driver(
        self,
        request: ModelBrokerAclReconcileRequest,
        loaded: Mapping[str, Any],
        target: str,
    ) -> ModelBrokerAclReconcileResult:
        try:
            connection, grants, runner, derived, uncovered = self._prepare(
                loaded, target
            )
            grants, _ = _with_moved_rows(grants, connection, runner)
            output = driver_broker_acl.apply(
                grants,
                connection,
                "apply" if request.mode == "apply" else "dry_run",
                runner,
            )
            reports = _REPORT.findall(output)
            code = int(bool(int(reports[-1][2])))
            return self._result(
                request, subprocess.CompletedProcess([], code, output, "")
            ).model_copy(update={"derived": derived, "uncovered_topics": uncovered})
        except (ValueError, OSError, RuntimeError, subprocess.TimeoutExpired) as error:
            return ModelBrokerAclReconcileResult(
                mode=request.mode, exit_code=2, error=str(error)
            )

    def _reconcile_driver(
        self,
        request: ModelBrokerAclReconcileRequest,
        loaded: Mapping[str, Any],
        target: str,
    ) -> ModelBrokerAclReconcileResult:
        """Plan the removals the contract's scope allows; reconcile mode also applies them."""
        try:
            connection, grants, runner, derived, uncovered = self._prepare(
                loaded, target
            )
            # The scoped overlays hold legitimate rows, and the principals overlay names the
            # logins this node may touch; either unreadable refuses the whole reconcile.
            known = frozenset(
                driver_broker_acl.AclGrant(**row)
                for row in scope_overlay_rows(
                    loaded["broker_acl_reconcile"], self._environ
                )
            )
            managed = managed_logins(loaded["broker_acl_reconcile"], self._environ)
            grants, moved = _with_moved_rows(grants, connection, runner)
            output = driver_broker_acl.reconcile(
                grants,
                connection,
                "reconcile" if request.mode == "reconcile" else "dry_run",
                runner,
                scope=driver_broker_acl.RemovalScope.from_mapping(
                    loaded["broker_acl_reconcile"].get("reconcile_scope")
                ),
                only_names=frozenset(request.remove_names),
                expected_removals=request.expected_removals,
                known=known | moved,
                managed_principals=managed,
            )
            result = self._result(
                request, subprocess.CompletedProcess([], 0, output, "")
            )
            if result.missing is None:
                raise ValueError("the broker listing could not be read")
            if request.mode == "reconcile":
                # Every removal the readback did not confirm still stands on the broker.
                failed = bool(result.missing) or not (
                    set(result.would_remove_rows) <= set(result.removed_rows)
                )
            else:
                failed = bool(result.missing) or bool(result.would_remove_rows)
            return result.model_copy(
                update={
                    "exit_code": int(failed),
                    "derived": derived,
                    "uncovered_topics": uncovered,
                }
            )
        except (ValueError, OSError, RuntimeError, subprocess.TimeoutExpired) as error:
            return ModelBrokerAclReconcileResult(
                mode=request.mode, exit_code=2, error=str(error)
            )

    @staticmethod
    def _result(
        request: ModelBrokerAclReconcileRequest,
        completed: subprocess.CompletedProcess[str],
    ) -> ModelBrokerAclReconcileResult:
        reports = _REPORT.findall(completed.stdout)
        # The last report line is the readback after the apply or the reconcile.
        counts = [int(value) for value in reports[-1]] if reports else [None] * 4

        lines = completed.stdout.splitlines()
        readback = max(
            (index for index, line in enumerate(lines) if _REPORT.search(line)),
            default=0,
        )

        def rows(prefix: str, start: int = 0) -> tuple[str, ...]:
            return tuple(
                line.removeprefix(f"{prefix} ")
                for line in lines[start:]
                if line.startswith(f"{prefix} ")
            )

        # A row the first listing lacked and the readback holds is not missing.
        missing_rows = rows("MISSING", readback)
        would_remove_rows = rows("REMOVE")
        # apply only: what the first listing lacked and the readback no longer names.
        created_rows: tuple[str, ...] = ()
        if request.mode == "apply" and readback:
            still_missing = set(missing_rows)
            created_rows = tuple(
                row for row in rows("MISSING") if row not in still_missing
            )
        removed_rows = rows("REMOVED")
        return ModelBrokerAclReconcileResult(
            mode=request.mode,
            exit_code=completed.returncode,
            declared=counts[0],
            live=counts[1],
            missing=counts[2],
            undeclared=counts[3],
            missing_rows=missing_rows if counts[2] else (),
            removed=len(removed_rows) if request.mode == "reconcile" else None,
            would_remove_rows=would_remove_rows,
            removed_rows=removed_rows,
            created_rows=created_rows,
            out_of_scope_rows=rows("OUT_OF_SCOPE"),
            held_rows=rows("HELD"),
            output=completed.stdout,
            error=completed.stderr.strip()[-400:],
        )
