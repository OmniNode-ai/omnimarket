# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ledger host's local wiring of the append handler (OMN-22185).

The handler reaches files only through its protocols. This module is where the
local adapters meet the contract: the ``append_if_absent`` section names the id
cell, the lock-file suffix beside the ledger and the lock wait, and an absent key
refuses by name, so none of them is a constant in code.
"""

import fcntl
import sys
from collections.abc import Iterable, Mapping
from importlib import resources
from pathlib import Path
from typing import IO, Any

import click
import yaml

from omnimarket.models.work_ledger_append import (
    EnumLedgerAppendMode,
    ModelAppendIfAbsentPolicy,
)
from omnimarket.nodes.node_work_ledger_append_effect.adapters.ledger_export import (
    export_watermark_path,
)
from omnimarket.nodes.node_work_ledger_append_effect.handlers.handler_work_ledger_append_effect import (
    HandlerWorkLedgerAppendEffect,
)
from omnimarket.nodes.node_work_ledger_append_effect.handlers.ledger_flip_fence import (
    LedgerFlipFence,
)
from omnimarket.nodes.node_work_ledger_append_effect.protocols import (
    LocalLedgerAppendCommand,
    LocalLedgerAppendLock,
    LocalLedgerFile,
    ProtocolLedgerAppendRunner,
)

_NODE = "node_work_ledger_append_effect"
_SECTION = "append_if_absent"


def load_append_if_absent_policy(
    contract: Mapping[str, Any] | None = None,
) -> ModelAppendIfAbsentPolicy:
    """The contract's ``append_if_absent`` section; an absent section or key refuses naming it."""
    if contract is None:
        contract = yaml.safe_load(
            resources.files(f"omnimarket.nodes.{_NODE}")
            .joinpath("contract.yaml")
            .read_text()
        )
    section = contract.get(_SECTION) if contract else None
    if not isinstance(section, dict):
        raise ValueError(f"{_NODE} contract declares no {_SECTION} section")
    for key in ModelAppendIfAbsentPolicy.model_fields:
        if key not in section:
            raise ValueError(f"{_NODE} contract {_SECTION}.{key} is absent")
    return ModelAppendIfAbsentPolicy(**section)


def local_serve_handler(
    runner: ProtocolLedgerAppendRunner,
    ledger: Path,
    host_name: str,
    writer_principals: Iterable[str],
    operator_principal: str | None,
) -> HandlerWorkLedgerAppendEffect:
    """The handler on a local ledger file, its check-then-append step under a flock beside it."""
    policy = load_append_if_absent_policy()
    if isinstance(runner, LocalLedgerAppendCommand):
        runner.guard_export(export_watermark_path(ledger))
    return HandlerWorkLedgerAppendEffect(
        runner,
        LocalLedgerFile(ledger),
        host_name,
        writer_principals=writer_principals,
        operator_principal=operator_principal,
        append_lock=LocalLedgerAppendLock(
            ledger.with_name(ledger.name + policy.lock_suffix),
            policy.lock_wait_seconds,
        ),
        append_if_absent=policy,
    )


class NoLedgerFile:
    """The reader of a serve that has no ledger file; the handler reads an absent file as empty."""

    def read_text(self) -> str:
        raise FileNotFoundError(
            "this serve has no ledger file: the database is the ledger"
        )


def database_serve_handler(
    host_name: str,
    writer_principals: Iterable[str],
    operator_principal: str | None,
) -> HandlerWorkLedgerAppendEffect:
    """The handler of a serve on the database alone, with no file to judge, append to or roll back to (OMN-19609)."""
    return HandlerWorkLedgerAppendEffect(
        None,
        NoLedgerFile(),
        host_name,
        writer_principals=writer_principals,
        operator_principal=operator_principal,
        append_if_absent=load_append_if_absent_policy(),
        fence=LedgerFlipFence(EnumLedgerAppendMode.BUS),
    )


_HELD_SERVE_LOCKS: list[IO[str]] = []


def take_serve_lock(ledger: Path) -> None:
    """Hold the one-serve-per-ledger lock for the life of the process, or exit naming why.

    A second serve process (or an old one still finishing after a rebalance) would let two
    check-then-append steps overlap (the ledger bus append model's REVIEW.md).
    """
    lock_path = ledger.with_name(ledger.name + ".work-ledger-serve.lock")
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock_file = lock_path.open("a+")
    except OSError as exc:
        click.echo(f"serve lock {lock_path}: {exc}", err=True)
        sys.exit(73)
    try:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        click.echo(
            f"another work-ledger serve process holds {lock_path}; refusing to start",
            err=True,
        )
        sys.exit(75)
    _HELD_SERVE_LOCKS.append(lock_file)
