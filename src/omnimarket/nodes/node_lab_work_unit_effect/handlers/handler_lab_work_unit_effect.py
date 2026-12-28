# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerLabWorkUnitEffect -- one heavy command at one pushed commit, on the
pool host this process runs on (OMN-20105).

Canonical def-B handler: ``handle(request: ModelLabWorkUnitRequest) ->
ModelLabWorkUnitReceipt``. No ``Plugin*`` base, no envelope type.

TRUST BOUNDARY. Anyone who can publish to the command topic can ask a pool
host to run a command, so before anything is fetched the handler refuses, with
a typed ``refused`` receipt:

* a unit addressed to another host (the serve process filters these out before
  the handler, so this is the second line, not the first);
* a repository owner outside ``allowed_owners``;
* an executable outside ``allowed_executables`` (the first argv word, by base
  name). The default set covers tests, builds, lint and lab-model code drafts
  (crush, claude). A leading ``env NAME=value ...`` is parsed into the unit's
  environment and the first word after it is the one checked; ``env`` itself is
  never allowed to run anything else. There is no Codex (operator ruling 2026-09-29). It holds
  no shell, but ``python`` and ``uv run`` execute whatever the repository at
  that sha holds, so the allowlist bounds the tool, not the code. The real
  boundary is who can publish to the command topic: the broker, and the owner
  check above (only code from the allowed GitHub owners is fetched).
"""

from __future__ import annotations

import asyncio
import logging
import socket
from pathlib import PurePosixPath
from typing import Literal

from omnimarket.handlers.delegation_scenario_settings import (
    ProtocolSettingStore,
    SecretStoreSettingsReader,
)
from omnimarket.nodes.node_lab_work_unit_effect.models.model_lab_work_unit import (
    EnumLabWorkUnitStatus,
    ModelLabWorkUnitReceipt,
    ModelLabWorkUnitRequest,
    split_env_prefix,
)
from omnimarket.nodes.node_lab_work_unit_effect.protocols.local_shell_work_runner import (
    LocalShellLabWorkExecutor,
    ProtocolLabWorkRunner,
    load_test_run_config,
)

logger = logging.getLogger(__name__)


DEFAULT_ALLOWED_OWNERS: frozenset[str] = frozenset({"OmniNode-ai"})
DEFAULT_ALLOWED_EXECUTABLES: frozenset[str] = frozenset(
    {
        "uv",
        "uvx",
        "pytest",
        "python",
        "python3",
        "ruff",
        "mypy",
        "pre-commit",
        "npm",
        "npx",
        "pnpm",
        "make",
        "cargo",
        "crush",
        "claude",
        "onex",
    }
)

#: Construction reads nothing; a read logs in through the host's own store identity.
_STORE_READER = SecretStoreSettingsReader()


class HandlerLabWorkUnitEffect:
    """EFFECT handler: run one lab work unit addressed to this host."""

    def __init__(
        self,
        host_name: str | None = None,
        runner: ProtocolLabWorkRunner | None = None,
        *,
        allowed_owners: frozenset[str] = DEFAULT_ALLOWED_OWNERS,
        allowed_executables: frozenset[str] = DEFAULT_ALLOWED_EXECUTABLES,
        settings_store: ProtocolSettingStore = _STORE_READER,
    ) -> None:
        # The pool name comes from the serve command line (a deployment fact);
        # a bare construction falls back to this machine's short host name.
        self._host = host_name or socket.gethostname().split(".", 1)[0]
        self._runner = runner or LocalShellLabWorkExecutor()
        self._owners = allowed_owners
        self._executables = allowed_executables
        self._settings_store = settings_store

    @property
    def handler_type(self) -> Literal["NODE_HANDLER"]:
        return "NODE_HANDLER"

    @property
    def handler_category(self) -> Literal["EFFECT"]:
        return "EFFECT"

    @property
    def host_name(self) -> str:
        return self._host

    async def handle(self, request: ModelLabWorkUnitRequest) -> ModelLabWorkUnitReceipt:
        refusal = self.refusal(request)
        if refusal is not None:
            return refusal
        if not self._is_test_run(request):
            return await asyncio.to_thread(self._runner.run, request, self._host)
        budget = await self._stored_budget()
        if budget is None:
            receipt = await asyncio.to_thread(self._runner.run, request, self._host)
            detail = "; ".join(
                part
                for part in (receipt.detail, "file-entry budget not stored")
                if part
            )
            return receipt.model_copy(update={"detail": detail})
        return await asyncio.to_thread(
            self._runner.run, request, self._host, file_entry_budget=budget
        )

    @staticmethod
    def _is_test_run(request: ModelLabWorkUnitRequest) -> bool:
        return request.kind == "test" or any(
            PurePosixPath(word).name == "pytest" for word in request.argv
        )

    async def _stored_budget(self) -> int | None:
        try:
            setting = load_test_run_config().file_entry_budget_setting
            secret = await self._settings_store.read(setting.folder, setting.key)
        except Exception as exc:
            logger.warning("file-entry budget not read: %s", type(exc).__name__)
            return None
        if secret is None:
            return None
        try:
            value = int(secret.get_secret_value().strip())
        except ValueError:
            return None
        return value if value > 0 else None

    def refusal(
        self, request: ModelLabWorkUnitRequest
    ) -> ModelLabWorkUnitReceipt | None:
        reason = ""
        owner = request.repo.split("/", 1)[0]
        # ``env NAME=value ... <command>`` runs <command> with the assignments in
        # its environment: the allowlist judges <command>, never ``env`` itself.
        _, command = split_env_prefix(request.argv)
        exe = PurePosixPath(command[0]).name if command else ""
        if request.target_host != self._host:
            reason = (
                f"addressed to {request.target_host!r}, this host is {self._host!r}"
            )
        elif owner not in self._owners:
            reason = (
                f"repository owner {owner!r} is not one this host runs "
                f"(allowed: {sorted(self._owners)})"
            )
        elif not command:
            reason = "env names no command to run after its assignments"
        elif exe not in self._executables:
            reason = (
                f"executable {exe!r} is not one this host runs "
                f"(allowed: {sorted(self._executables)})"
            )
        if not reason:
            return None
        logger.warning("lab work unit %s refused: %s", request.work_unit_id, reason)
        return ModelLabWorkUnitReceipt(
            work_unit_id=request.work_unit_id,
            target_host=request.target_host,
            host=self._host,
            repo=request.repo,
            commit_sha=request.commit_sha,
            lane=request.lane,
            kind=request.kind,
            status=EnumLabWorkUnitStatus.REFUSED,
            detail=f"{reason}; nothing was fetched or run",
        )


__all__ = [
    "DEFAULT_ALLOWED_EXECUTABLES",
    "DEFAULT_ALLOWED_OWNERS",
    "HandlerLabWorkUnitEffect",
]
