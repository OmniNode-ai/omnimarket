# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Install the dev host's ``secret_store`` block and workspace config root as a ``dev_host_config`` unit (OMN-26464).

The unit runs no job. An install renders the whole ``~/.onex/config.yaml`` document (the existing blocks kept, the
overlay's ``secret_store`` block added), pipes it to the unit's declared ``apply_argv`` (``onex bootstrap apply``, which
writes what it is piped), and writes the workspace config root as an environment binding file beside it, because the root
is an environment variable of the unit and never a ``config.yaml`` key. The store block's values come from the node overlay
the unit names under ``overlay_node``; the render itself is ``dev_host_config_render``.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml

from omnimarket.handlers.node_overlay_reader import (
    OVERLAY_FILE_NAME,
    OVERLAY_ROOTS_ENV,
    NodeOverlayError,
    pinned_overlay_root,
)
from omnimarket.models.secret_store import SECRET_STORE_BLOCK
from omnimarket.nodes.node_host_installer_registry_units.handlers.dev_host_config_render import (
    WORKSPACE_ROOT_ENV,
    doctor_dev_host_config,
    render_dev_host_config,
    workspace_root_binding,
)
from omnimarket.nodes.node_host_installer_registry_units.models.model_registry_units import (
    ModelRegistryUnitsRequest,
    ModelRegistryUnitsResult,
)

Applier = Callable[[list[str], str], "subprocess.CompletedProcess[str]"]

CONFIG_PATH = Path(".onex") / "config.yaml"
BINDING_PATH = Path(".onex") / "workspace.env"


def bootstrap_apply(argv: list[str], text: str) -> subprocess.CompletedProcess[str]:
    """Run the declared apply command with ``text`` on its standard input."""
    try:
        return subprocess.run(
            argv, input=text, capture_output=True, text=True, check=False, timeout=120
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return subprocess.CompletedProcess(argv, 127, "", str(exc))


def _store_block(unit: dict[str, Any], environment: dict[str, str]) -> dict[str, Any]:
    node = str(unit["overlay_node"])
    try:
        root = pinned_overlay_root(
            node, {OVERLAY_ROOTS_ENV: environment.get(OVERLAY_ROOTS_ENV, "")}
        )
    except NodeOverlayError:
        raise ValueError(f"no {node} overlay under {OVERLAY_ROOTS_ENV}") from None
    path = root / node / OVERLAY_FILE_NAME
    document = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    block = document.get(SECRET_STORE_BLOCK) if isinstance(document, dict) else None
    if not isinstance(block, dict):
        raise ValueError(f"{path} holds no {SECRET_STORE_BLOCK} block")
    return dict(block)


def _binding_lines(root: Path, environment: dict[str, str]) -> list[str]:
    """The environment binding: the workspace root line, then the unit's other declared entries in declaration order."""
    return [
        workspace_root_binding(root),
        *(
            f"{name}={value}"
            for name, value in environment.items()
            if name != WORKSPACE_ROOT_ENV
        ),
    ]


def _missing_bindings(binding_path: Path, wanted: list[str]) -> list[str]:
    try:
        present = set(binding_path.read_text(encoding="utf-8").splitlines())
    except OSError:
        present = set()
    return [line.partition("=")[0] for line in wanted if line not in present]


def run_dev_host_config(
    request: ModelRegistryUnitsRequest,
    unit: dict[str, Any],
    *,
    environment: dict[str, str],
    apply: Applier = bootstrap_apply,
) -> ModelRegistryUnitsResult:
    """One request on one ``dev_host_config`` unit; ``environment`` is the unit's filled environment."""

    def result(
        code: int, out: str = "", err: str = "", rendered: str = ""
    ) -> ModelRegistryUnitsResult:
        return ModelRegistryUnitsResult(
            unit=request.unit,
            mode=request.mode,
            status="failure" if code else "success",
            exit_code=code,
            stdout=out,
            stderr=err,
            rendered=rendered,
            project=str(Path(request.registry_root)),
        )

    home = Path(request.home)
    config_path = home / CONFIG_PATH
    binding_path = home / BINDING_PATH
    root_text = environment.get(WORKSPACE_ROOT_ENV, "")
    root = Path(root_text) if root_text else None

    if request.mode == "status":
        try:
            config = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError) as exc:
            return result(1, err=f"{config_path} is unreadable: {exc}\n")
        findings = doctor_dev_host_config(config, root)
        if root is not None:
            try:
                wanted = _binding_lines(root, environment)
            except ValueError:
                wanted = []
            findings.extend(
                f"{binding_path} does not bind {name}"
                for name in _missing_bindings(binding_path, wanted)
            )
        if findings:
            return result(1, err="".join(f"{line}\n" for line in findings))
        return result(
            0, out=f"{request.unit}: secret_store block and workspace root in place\n"
        )
    if request.mode not in ("dry-run", "install"):
        return result(
            1,
            err=f"{request.unit} runs no job and removes nothing; {request.mode} is not a mode it has\n",
        )
    if root is None:
        return result(
            1,
            err=f"{request.unit} needs the workspace config root ({WORKSPACE_ROOT_ENV})\n",
        )
    try:
        existing = (
            config_path.read_text(encoding="utf-8") if config_path.is_file() else ""
        )
        block = _store_block(unit, environment)
        text = render_dev_host_config(existing, block, root)
        binding = "\n".join(_binding_lines(root, environment)) + "\n"
    except (OSError, ValueError, yaml.YAMLError) as exc:
        return result(1, err=f"{request.unit}: {exc}\n")
    if request.mode == "dry-run":
        return result(
            0,
            out=f"dry-run: would apply {config_path} and {binding_path}; nothing was written\n",
            rendered=yaml.safe_dump({SECRET_STORE_BLOCK: block}, sort_keys=False)
            + "---\n"
            + binding,
        )
    done = apply([str(part) for part in unit["apply_argv"]], text)
    if done.returncode != 0:
        return result(
            done.returncode,
            err=f"{' '.join(unit['apply_argv'])} exited {done.returncode}: {done.stderr}",
        )
    binding_path.parent.mkdir(parents=True, exist_ok=True)
    binding_path.write_text(binding, encoding="utf-8")
    return result(
        0, out=f"{request.unit}: applied {config_path} and wrote {binding_path}\n"
    )


__all__ = ["bootstrap_apply", "run_dev_host_config"]
