# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Declare the cloud ingest door's HTTPS front and the principal issuer's front as a ``tailnet_serve_fronts`` unit (OMN-25549).

The unit runs no job. An install applies only the fronts the host's ``tailscale serve status`` lacks, reads them back,
and ``--status`` is the drift reading. A front's target is its literal ``target`` or ``request.serve_upstreams[target_input]``;
a scoped front whose ``set_path`` is empty or ``"/"`` is refused.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable, Sequence
from typing import Any

from omnimarket.nodes.node_host_installer_registry_units.models.model_registry_units import (
    ModelRegistryUnitsRequest,
    ModelRegistryUnitsResult,
)

# A tailscale serve upstream is the host's own loopback runtime port, declared by the unit's upstream_port.
_LOOPBACK_HOST = "127.0.0.1"

Runner = Callable[[Sequence[str]], "subprocess.CompletedProcess[str]"]


def _front_target(
    front: dict[str, Any],
    serve_upstreams: dict[str, str],
) -> str:
    """Resolve a front's target: its literal ``target``, or ``serve_upstreams[target_input]``."""
    if "target" in front:
        return str(front["target"])
    if "upstream_port" in front:
        return (
            f"http://{_LOOPBACK_HOST}:{int(front['upstream_port'])}{front['set_path']}"
        )
    key = str(front.get("target_input", ""))
    if key not in serve_upstreams:
        raise ValueError(
            f"front {front['name']!r} needs upstream {key!r}, which the request does not supply"
        )
    return serve_upstreams[key]


def _front_argv(
    serve_argv: list[str],
    front: dict[str, Any],
    target: str,
) -> list[str]:
    """The tailscale serve command for one front."""
    port = int(front["https_port"])
    argv = [*serve_argv, "serve", "--bg", f"--https={port}"]
    if "set_path" in front:
        argv.append(f"--set-path={front['set_path']}")
    argv.append(target)
    return argv


def _read_serve_table(
    run: Runner,
    serve_argv: list[str],
) -> dict[str, Any]:
    """Read the host's tailscale serve status and return the Web table."""
    done = run([*serve_argv, "serve", "status", "--json"])
    if done.returncode != 0:
        return {}
    try:
        document = json.loads(done.stdout)
    except (json.JSONDecodeError, ValueError):
        return {}
    web = document.get("Web")
    return web if isinstance(web, dict) else {}


def _front_in_place(
    web: dict[str, Any],
    port: int,
    path: str,
    target: str,
) -> bool:
    """Whether a front is already served at the right port, path and target."""
    suffix = f":{port}"
    for key, entry in web.items():
        if not key.endswith(suffix):
            continue
        if not isinstance(entry, dict):
            continue
        handlers = entry.get("Handlers")
        if not isinstance(handlers, dict):
            continue
        handler = handlers.get(path)
        if isinstance(handler, dict) and handler.get("Proxy") == target:
            return True
    return False


def run_serve_fronts(
    request: ModelRegistryUnitsRequest,
    unit: dict[str, Any],
    *,
    run: Runner,
) -> ModelRegistryUnitsResult:
    """One request on one ``tailnet_serve_fronts`` unit."""

    def result(
        code: int,
        out: str = "",
        err: str = "",
        rendered: str = "",
    ) -> ModelRegistryUnitsResult:
        return ModelRegistryUnitsResult(
            unit=request.unit,
            mode=request.mode,
            status="failure" if code else "success",
            exit_code=code,
            stdout=out,
            stderr=err,
            rendered=rendered,
            project=str(request.registry_root),
        )

    if request.mode not in ("dry-run", "install", "status"):
        return result(
            1,
            err=f"{request.unit} has no mode {request.mode!r}; it runs dry-run, install and status\n",
        )

    serve_argv = [str(part) for part in unit.get("serve_argv", ["tailscale"])]
    fronts: list[dict[str, Any]] = unit.get("fronts", [])
    serve_upstreams: dict[str, str] = getattr(request, "serve_upstreams", None) or {}

    # Resolve every front's target and validate scoped paths before running anything.
    resolved: list[tuple[dict[str, Any], str, list[str]]] = []
    for front in fronts:
        name = str(front["name"])
        try:
            target = _front_target(front, serve_upstreams)
        except ValueError:
            return result(
                1,
                err=f"{name}: {front.get('target_input', '?')} upstream is not supplied\n",
            )
        set_path = str(front.get("set_path", "/"))
        if front.get("scoped") and set_path in ("", "/"):
            return result(
                1,
                err=f"{name} is scoped but its set_path is the root; a scoped front must name a path\n",
            )
        argv = _front_argv(serve_argv, front, target)
        resolved.append((front, target, argv))

    if request.mode == "dry-run":
        lines = [" ".join(argv) for _, _, argv in resolved]
        rendered = "\n".join(lines) + "\n"
        return result(
            0,
            out=f"dry-run: would apply {len(resolved)} front(s); nothing was run\n",
            rendered=rendered,
        )

    # Read the current serve table.
    web = _read_serve_table(run, serve_argv)

    if request.mode == "status":
        drifted: list[str] = []
        for front, target, _argv in resolved:
            port = int(front["https_port"])
            path = str(front.get("set_path", "/"))
            if not _front_in_place(web, port, path, target):
                drifted.append(str(front["name"]))
        if drifted:
            return result(
                1,
                err="".join(f"{name} is not in place\n" for name in drifted),
            )
        return result(
            0,
            out=f"{request.unit}: all {len(resolved)} front(s) in place\n",
        )

    # Install: apply only fronts not already in place.
    applied_any = False
    for front, target, argv in resolved:
        port = int(front["https_port"])
        path = str(front.get("set_path", "/"))
        if _front_in_place(web, port, path, target):
            continue
        done = run(argv)
        if done.returncode != 0:
            return result(
                done.returncode,
                err=f"{' '.join(argv)} exited {done.returncode}: {done.stderr}\n",
            )
        applied_any = True

    # Re-read and verify no drift remains.
    web_after = _read_serve_table(run, serve_argv)
    still_drifted: list[str] = []
    for front, target, _argv in resolved:
        port = int(front["https_port"])
        path = str(front.get("set_path", "/"))
        if not _front_in_place(web_after, port, path, target):
            still_drifted.append(str(front["name"]))
    if still_drifted:
        return result(
            1,
            err="".join(
                f"{name} is still not in place after install\n"
                for name in still_drifted
            ),
        )

    out = (
        f"{request.unit}: applied {len(resolved)} front(s)\n"
        if applied_any
        else f"{request.unit}: all {len(resolved)} front(s) already in place\n"
    )
    return result(0, out=out)


__all__ = ["run_serve_fronts"]
