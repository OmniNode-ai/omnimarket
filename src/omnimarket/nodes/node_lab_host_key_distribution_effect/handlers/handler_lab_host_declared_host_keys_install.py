# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Install what the lab host table declares into the selected hosts: public host keys into known_hosts, ssh aliases into ssh config.

The ssh alias half (OMN-27502) renders the table's ``Host <name>`` entries. A lab host reaches a peer by its table name, and the name
used to come from a hand-set ``Host`` entry on each lab host, one of which named a tailnet host that no longer answers. For every row
that declares ``ssh_reachable`` (an out-of-placement machine the lab hosts still ssh to), each destination host carries a managed block
with the row's lab address and login at the top of its ssh config, so it wins over any hand-set entry.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path

import yaml

from omnimarket.handlers.node_overlay_reader import (
    NodeOverlayError,
)
from omnimarket.handlers.overlay_keys import resolve_lab_hosts_table
from omnimarket.models.lab_host_key import EnumKeyFile, EnumLineState
from omnimarket.models.overlay_keys import ModelLabHostRow, ModelLabHostsTable

from ..models.model_lab_host_declared_host_keys_install import (
    ModelLabHostDeclaredHostKeysInstallRequest,
    ModelLabHostSshAliasesInstallRequest,
)
from ..models.model_lab_host_public_keys_install import (
    EnumHostInstallStatus,
    ModelHostInstallResult,
    ModelLabHostPublicKeysInstallResult,
)
from ..protocols.protocol_host_key_transport import (
    HostTransportError,
    ProtocolHostKeyTransport,
    ProtocolHostSshAliasTransport,
)
from .adapter_ssh_host_key_transport import SshHostKeyTransport

_NAME_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]*$")


def _patterns_for(peer: ModelLabHostRow) -> str:
    names = [
        peer.name,
        peer.target.rsplit("@", 1)[-1],
        *(target.rsplit("@", 1)[-1] for target in peer.fallback_targets),
    ]
    return ",".join(dict.fromkeys(name for name in names if _NAME_RE.fullmatch(name)))


def scope_rows(
    table: ModelLabHostsTable, names: tuple[str, ...]
) -> list[ModelLabHostRow]:
    """Every row of the table, or the named rows in the order named; an unknown name is refused."""
    by_name = {host.name: host for host in table.hosts}
    if not names:
        return list(table.hosts)
    unknown = [name for name in dict.fromkeys(names) if name not in by_name]
    if unknown:
        raise ValueError(f"unknown host {unknown[0]!r}")
    return [by_name[name] for name in dict.fromkeys(names)]


class HandlerLabHostDeclaredHostKeysInstall:
    """Ensure every declared host key of every declaring row in each destination's known_hosts."""

    def __init__(
        self,
        transport: ProtocolHostKeyTransport | None = None,
        table_source: Callable[[], ModelLabHostsTable] | None = None,
    ) -> None:
        self._transport = transport
        self._table_source = table_source or resolve_lab_hosts_table

    def handle(
        self, request: ModelLabHostDeclaredHostKeysInstallRequest
    ) -> ModelLabHostPublicKeysInstallResult:
        try:
            if request.table is not None:
                table = request.table
            elif request.table_path is not None:
                table = ModelLabHostsTable.model_validate(
                    yaml.safe_load(Path(request.table_path).read_text(encoding="utf-8"))
                )
            else:
                table = self._table_source()
            peers = [row for row in table.hosts if row.host_keys]
            if not peers:
                return ModelLabHostPublicKeysInstallResult(
                    dry_run=request.dry_run,
                    exit_code=2,
                    refusal="no lab host declares host_keys",
                )
            rows = scope_rows(table, request.hosts)
        except (OSError, ValueError, yaml.YAMLError, NodeOverlayError) as exc:
            return ModelLabHostPublicKeysInstallResult(
                dry_run=request.dry_run, exit_code=2, refusal=str(exc)
            )
        transport = (
            self._transport
            if self._transport is not None
            else SshHostKeyTransport(
                local_host=request.local_host, timeout_s=request.timeout_s
            )
        )
        results = tuple(
            self._destination(row, peers, request, transport) for row in rows
        )
        failed = any(r.status == EnumHostInstallStatus.REFUSED for r in results)
        return ModelLabHostPublicKeysInstallResult(
            dry_run=request.dry_run, hosts=results, exit_code=1 if failed else 0
        )

    def _destination(
        self,
        destination: ModelLabHostRow,
        peers: list[ModelLabHostRow],
        request: ModelLabHostDeclaredHostKeysInstallRequest,
        transport: ProtocolHostKeyTransport,
    ) -> ModelHostInstallResult:
        if not destination.takes_ssh_installs:
            return ModelHostInstallResult(
                host=destination.name,
                status=EnumHostInstallStatus.SKIPPED,
                detail=f"unavailable: {destination.unavailable_reason or 'not available'}",
            )
        added = 0
        present = 0
        try:
            # A host's own row is installed too: a job that runs on a host may ssh that host by its declared names.
            for peer in peers:
                patterns = _patterns_for(peer)
                for key in peer.host_keys:
                    line = f"{patterns} {key}"
                    state = transport.ensure_line(
                        destination,
                        EnumKeyFile.KNOWN_HOSTS,
                        line,
                        line,
                        apply=not request.dry_run,
                    )
                    if state == EnumLineState.PRESENT:
                        present += 1
                    else:
                        added += 1
        except (HostTransportError, ValueError) as exc:
            return ModelHostInstallResult(
                host=destination.name,
                status=EnumHostInstallStatus.REFUSED,
                keys_added=added,
                keys_present=present,
                detail=str(exc),
            )
        return ModelHostInstallResult(
            host=destination.name,
            status=EnumHostInstallStatus.PLANNED
            if request.dry_run
            else EnumHostInstallStatus.OK,
            keys_added=added,
            keys_present=present,
        )


_ADDRESS_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.:-]*$")


def render_alias(row: ModelLabHostRow) -> str:
    """The ssh config lines of one row: its name as ``Host``, its target's host part and its login."""
    login, _, address = row.target.rpartition("@")
    if _NAME_RE.fullmatch(row.name) is None or _ADDRESS_RE.fullmatch(address) is None:
        raise ValueError(
            f"lab host {row.name!r}: name or target is not a plain host name"
        )
    user = row.ssh_user or login or None
    lines = [f"Host {row.name}", f"  HostName {address}"]
    if user:
        lines.append(f"  User {user}")
    if row.proxy_jump:
        lines.append(f"  ProxyJump {row.proxy_jump}")
    if row.ssh_identity:
        lines.append(f"  IdentityFile {row.ssh_identity}")
    return "\n".join(lines)


class HandlerLabHostSshAliasesInstall:
    """Ensure every ssh_reachable row's alias block in each destination's ssh config; a second run changes nothing."""

    def __init__(
        self,
        transport: ProtocolHostSshAliasTransport | None = None,
        table_source: Callable[[], ModelLabHostsTable] | None = None,
    ) -> None:
        self._transport = transport
        self._table_source = table_source or resolve_lab_hosts_table

    def handle(
        self, request: ModelLabHostSshAliasesInstallRequest
    ) -> ModelLabHostPublicKeysInstallResult:
        try:
            if request.table is not None:
                table = request.table
            elif request.table_path is not None:
                table = ModelLabHostsTable.model_validate(
                    yaml.safe_load(Path(request.table_path).read_text(encoding="utf-8"))
                )
            else:
                table = self._table_source()
            peers = [row for row in table.hosts if row.ssh_reachable]
            if not peers:
                return ModelLabHostPublicKeysInstallResult(
                    dry_run=request.dry_run,
                    exit_code=2,
                    refusal="no lab host declares ssh_reachable",
                )
            aliases = {row.name: render_alias(row) for row in peers}
            rows = scope_rows(table, request.hosts)
        except (OSError, ValueError, yaml.YAMLError, NodeOverlayError) as exc:
            return ModelLabHostPublicKeysInstallResult(
                dry_run=request.dry_run, exit_code=2, refusal=str(exc)
            )
        transport = (
            self._transport
            if self._transport is not None
            else SshHostKeyTransport(
                local_host=request.local_host, timeout_s=request.timeout_s
            )
        )
        results = tuple(
            self._destination(row, aliases, request, transport) for row in rows
        )
        failed = any(r.status == EnumHostInstallStatus.REFUSED for r in results)
        return ModelLabHostPublicKeysInstallResult(
            dry_run=request.dry_run, hosts=results, exit_code=1 if failed else 0
        )

    def _destination(
        self,
        destination: ModelLabHostRow,
        aliases: dict[str, str],
        request: ModelLabHostSshAliasesInstallRequest,
        transport: ProtocolHostSshAliasTransport,
    ) -> ModelHostInstallResult:
        if not destination.takes_ssh_installs:
            return ModelHostInstallResult(
                host=destination.name,
                status=EnumHostInstallStatus.SKIPPED,
                detail=f"unavailable: {destination.unavailable_reason or 'not available'}",
            )
        added = 0
        present = 0
        try:
            for name, body in aliases.items():
                if name == destination.name:
                    continue
                state = transport.ensure_ssh_alias(
                    destination, name, body, apply=not request.dry_run
                )
                if state == EnumLineState.PRESENT:
                    present += 1
                else:
                    added += 1
        except (HostTransportError, ValueError) as exc:
            return ModelHostInstallResult(
                host=destination.name,
                status=EnumHostInstallStatus.REFUSED,
                keys_added=added,
                keys_present=present,
                detail=str(exc),
            )
        return ModelHostInstallResult(
            host=destination.name,
            status=EnumHostInstallStatus.PLANNED
            if request.dry_run
            else EnumHostInstallStatus.OK,
            keys_added=added,
            keys_present=present,
        )
