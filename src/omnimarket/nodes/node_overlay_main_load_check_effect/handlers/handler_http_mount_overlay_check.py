# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Refuses an http_mount node whose app loads its overlay with no default when overlay-repo main holds no document for it (OMN-26490).

node_auth_provision_effect merged with an overlay example whose every setting is a settings store reference, so the added-nodes check
(``handler_overlay_required_check``) judged it to need no overlay file. Its http app, however, calls the overlay loader with no
default, and the loader raises NodeOverlayNotFoundError when the file is absent: dev answered 503 to every request. This check asks
the question the loader asks: does the node's HTTP mount factory call ``load_overlay`` or ``load_structured_overlay`` with no
``default``, and if so is ``<overlay repo>/<overlay id>/overlay.yaml`` on overlay-repo main, or added by a merged overlay-repo pull request the pull
request body names? It is a separate check: it does not change what the added-nodes check requires.

It judges the node contracts a pull request adds or changes. Settings values belong in the settings store; this check only asks that
the file the loader insists on exists.
"""

from __future__ import annotations

import ast
from collections.abc import Callable
from pathlib import Path

import yaml

from omnimarket.nodes.node_overlay_main_load_check_effect.handlers.adapter_git_overlay_history import (
    NODES_DIR,
)
from omnimarket.nodes.node_overlay_main_load_check_effect.handlers.handler_overlay_required_check import (
    OverlayContractUnreadableError,
    named_overlay_prs,
    overlay_path,
)
from omnimarket.nodes.node_overlay_main_load_check_effect.models.model_overlay_required_check import (
    ModelOverlayRequiredCommand,
    ModelOverlayRequiredFinding,
    ModelOverlayRequiredResult,
)

OVERLAY_REPO = "overlay" + "s"
OVERLAY_LOADERS = frozenset({"load_overlay", "load_structured_overlay"})


def loads_overlay_without_default(source: str) -> bool:
    """True when the module calls an overlay loader and no such call passes a ``default``."""
    loads = [
        node
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call)
        and (
            getattr(node.func, "id", None) in OVERLAY_LOADERS
            or getattr(node.func, "attr", None) in OVERLAY_LOADERS
        )
    ]
    return bool(loads) and not any(
        kw.arg == "default" for call in loads for kw in call.keywords
    )


def http_mount_overlay_id(repo_root: Path, node: str) -> str | None:
    """The overlay id the node's HTTP mount factory needs, or ``None`` when it has no mount or its factory loads with a default."""
    contract = repo_root / NODES_DIR / node / "contract.yaml"
    try:
        raw = yaml.safe_load(contract.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        raise OverlayContractUnreadableError(
            f"{contract} is unreadable ({type(exc).__name__})"
        ) from None
    mount = raw.get("http_mount") if isinstance(raw, dict) else None
    if not isinstance(mount, dict):
        return None
    factory = mount.get("factory")
    if not isinstance(factory, str) or ":" not in factory:
        raise OverlayContractUnreadableError(
            f"{contract} http_mount.factory is not module:callable"
        )
    module_file = (
        repo_root / "src" / (factory.split(":", 1)[0].replace(".", "/") + ".py")
    )
    try:
        source = module_file.read_text(encoding="utf-8")
        needs = loads_overlay_without_default(source)
    except (OSError, UnicodeError, SyntaxError) as exc:
        raise OverlayContractUnreadableError(
            f"{module_file} (factory of {node}) is unreadable ({type(exc).__name__})"
        ) from None
    if not needs:
        return None
    block = raw.get("overlay")
    named = block.get("node") if isinstance(block, dict) else None
    return named if isinstance(named, str) and named else node


class HandlerHttpMountOverlayCheck:
    """Judges the http_mount nodes a pull request adds or changes against the overlay-repo tree."""

    def __init__(self, *, merged_pr_adds: Callable[[Path, int, str], bool]) -> None:
        self._merged_pr_adds = merged_pr_adds

    def _named_pr_adds(
        self, command: ModelOverlayRequiredCommand, overlay_id: str
    ) -> bool:
        if command.overlays_checkout is None:
            return False
        checkout = Path(command.overlays_checkout)
        return any(
            self._merged_pr_adds(checkout, pr, overlay_id)
            for pr in named_overlay_prs(command.pr_body)
        )

    def handle(
        self, command: ModelOverlayRequiredCommand
    ) -> ModelOverlayRequiredResult:
        overlays_root = Path(command.overlays_root)
        findings: list[ModelOverlayRequiredFinding] = []
        for node in command.nodes:
            try:
                overlay_id = http_mount_overlay_id(Path(command.repo_root), node)
            except OverlayContractUnreadableError as exc:
                findings.append(
                    ModelOverlayRequiredFinding(
                        node=node,
                        overlay_id="",
                        looked_for="",
                        detail=f"{exc}: what the mount requires cannot be judged",
                    )
                )
                continue
            if overlay_id is None:
                continue
            looked_for = overlay_path(overlays_root, overlay_id)
            if looked_for.is_file() or self._named_pr_adds(command, overlay_id):
                continue
            findings.append(
                ModelOverlayRequiredFinding(
                    node=node,
                    overlay_id=overlay_id,
                    looked_for=str(looked_for),
                    detail=(
                        f"{node} mounts an HTTP app whose factory loads its overlay with no default, so the runtime answers 503 "
                        f"to every request while overlay-repo main has no {looked_for}. Either merge that overlay first, or name "
                        f"the merged overlay-repo pull request that adds it in the pull request body (as {OVERLAY_REPO}#<number>). "
                        f"Settings values belong in the settings store, never in that file."
                    ),
                )
            )
        return ModelOverlayRequiredResult(
            ok=not findings, judged=command.nodes, findings=tuple(findings)
        )
