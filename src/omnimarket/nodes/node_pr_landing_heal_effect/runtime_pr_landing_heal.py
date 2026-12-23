# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Run one contract heal pass: a JSON request on stdin, the result on stdout.

The heal reads and pushes from the canonical clones under ``--repos-root``; the git time limits are the contract's.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Sequence
from importlib import resources
from pathlib import Path

import yaml
from omnibase_core.models.container.model_onex_container import ModelONEXContainer

from omnimarket.handlers.scm.scm_contract_git import LocalCloneContractGit
from omnimarket.handlers.scm.scm_contract_merge_driver import ContractMergeDriver
from omnimarket.nodes.node_pr_landing_heal_effect.handlers.handler_pr_landing_heal import (
    HEAL_PORT,
    ContractUnionHealPort,
    HandlerPrLandingHeal,
)
from omnimarket.nodes.node_pr_landing_heal_effect.models.model_pr_landing_heal import (
    ModelPrLandingHealRequest,
)

NODE_PACKAGE = "omnimarket.nodes.node_pr_landing_heal_effect"


async def heal_container(repos_root: Path) -> ModelONEXContainer:
    """The container the heal handler resolves its port from."""
    text = resources.files(NODE_PACKAGE).joinpath("contract.yaml").read_text("utf-8")
    limits = yaml.safe_load(text)["git_limits"]
    git = LocalCloneContractGit(
        repos_root,
        read_timeout_s=float(limits["read_timeout_s"]),
        commit_timeout_s=float(limits["commit_timeout_s"]),
        push_timeout_s=float(limits["push_timeout_s"]),
    )
    container = ModelONEXContainer()
    await container.service_registry.register_instance(
        HEAL_PORT,
        ContractUnionHealPort(
            git, ContractMergeDriver(timeout_s=float(limits["read_timeout_s"]))
        ),
    )
    return container


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="onex-pr-landing-heal")
    parser.add_argument("--repos-root", required=True, type=Path)
    args = parser.parse_args(argv)
    request = ModelPrLandingHealRequest.model_validate_json(sys.stdin.read())
    handler = HandlerPrLandingHeal(asyncio.run(heal_container(args.repos_root)))
    sys.stdout.write(handler.handle(request).model_dump_json() + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
