# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read whether a plugin tree just installed loads on this host, with no model call.

The engine prints a startup line naming the plugins it loaded and the errors it met.
The handler loads the tree in an empty config and home, with no credential in the
environment and no API address to send to, reads that line and ends the process. A reading that could not be taken is ``unreadable``, never ``loaded``.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import tempfile
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from omnimarket.nodes.node_install_load_probe_effect.models.model_install_load_probe import (
    EnumInstallLoadVerdict,
    ModelInstallLoadProbeRequest,
    ModelInstallLoadProbeResult,
)

# Not an address: the engine refuses to send a request to it, so no model is reached.
_NO_API = "closed"
_PROMPT = "load-check"
# What a tree ships that a session must list under the plugin's name.
_COMMAND_GLOBS = ("skills/*/SKILL.md", "commands/**/*.md")


class _UnreadableError(Exception):
    """The reading could not be taken."""


class _NotLoadedError(Exception):
    """The reading was taken and the host does not load this tree."""


class HandlerInstallLoadProbe:
    """One installed tree in, one verdict out."""

    def handle(
        self, request: ModelInstallLoadProbeRequest
    ) -> ModelInstallLoadProbeResult:
        facts: dict[str, Any] = {}
        try:
            facts["installed_version"] = self._installed_version(request)
            init = self._startup_line(request)
            self._judge(request, init, facts)
        except _NotLoadedError as exc:
            return self._result(
                request, EnumInstallLoadVerdict.NOT_LOADED, str(exc), facts
            )
        except _UnreadableError as exc:
            return self._result(
                request, EnumInstallLoadVerdict.UNREADABLE, str(exc), facts
            )
        return self._result(
            request,
            EnumInstallLoadVerdict.LOADED,
            "the session loaded the plugin from this tree",
            facts,
        )

    @staticmethod
    def _result(
        request: ModelInstallLoadProbeRequest,
        verdict: EnumInstallLoadVerdict,
        reason: str,
        facts: Mapping[str, Any],
    ) -> ModelInstallLoadProbeResult:
        return ModelInstallLoadProbeResult(
            verdict=verdict,
            status="passed" if verdict is EnumInstallLoadVerdict.LOADED else "failed",
            reason=reason,
            plugin=request.plugin,
            install_path=request.install_path,
            **facts,
        )

    @staticmethod
    def _installed_version(request: ModelInstallLoadProbeRequest) -> str:
        """The version this host's record names for this tree; empty when no record is given."""
        if not request.installed_plugins:
            return ""
        try:
            record = json.loads(
                Path(request.installed_plugins).read_text(encoding="utf-8")
            )
            entries = record["plugins"].get(request.plugin, [])
            tree = os.path.realpath(request.install_path)
            mine = [e for e in entries if os.path.realpath(e["installPath"]) == tree]
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            raise _UnreadableError(
                f"the installed record did not read: {type(exc).__name__}"
            ) from exc
        if not mine:
            raise _NotLoadedError(
                f"the installed record does not name this tree for {request.plugin}"
            )
        version = mine[0].get("version")
        if not isinstance(version, str) or not version:
            raise _UnreadableError(
                "the installed record names no version for this tree"
            )
        return version

    @staticmethod
    def _startup_line(request: ModelInstallLoadProbeRequest) -> Mapping[str, Any]:
        """The engine's ``system/init`` line for a session that loads only this tree."""
        executable = shutil.which(request.engine)
        if executable is None:
            raise _UnreadableError(f"no executable {request.engine} on this host")
        with tempfile.TemporaryDirectory(
            prefix="load-probe-", ignore_cleanup_errors=True
        ) as home:
            # Built from nothing: no credential, setting or hook of the caller reaches the engine.
            env = {
                "PATH": f"{Path(executable).parent}{os.pathsep}{os.defpath}",
                "HOME": home,
                "CLAUDE_CONFIG_DIR": str(Path(home) / "config"),
                "ANTHROPIC_BASE_URL": _NO_API,
                "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            }
            argv = [
                executable,
                "-p",
                "--output-format",
                "stream-json",
                "--verbose",
                "--plugin-dir",
                str(Path(request.install_path).resolve()),
                "--strict-mcp-config",
                "--no-session-persistence",
                "--settings",
                json.dumps({"disableAllHooks": True}),
                _PROMPT,
            ]
            said = Path(home) / "stderr"
            try:
                with said.open("wb") as errors:
                    process = subprocess.Popen(
                        argv,
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.PIPE,
                        stderr=errors,
                        cwd=home,
                        env=env,
                        text=True,
                        errors="replace",
                        start_new_session=True,
                    )
            except OSError as exc:
                raise _UnreadableError(
                    f"the engine did not start: {type(exc).__name__}"
                ) from exc

            def stop() -> None:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    process.kill()

            deadline = threading.Timer(request.timeout_s, stop)
            deadline.start()
            try:
                assert process.stdout is not None
                for line in process.stdout:
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    if (
                        isinstance(event, dict)
                        and event.get("type") == "system"
                        and event.get("subtype") == "init"
                    ):
                        return event
            finally:
                deadline.cancel()
                stop()
                process.wait()
                if process.stdout is not None:
                    process.stdout.close()
            tail = said.read_text(encoding="utf-8", errors="replace").strip()
            raise _UnreadableError(
                f"no startup line within {request.timeout_s:g}s (exit {process.returncode}): "
                f"{tail.splitlines()[-1] if tail else 'nothing on stderr'}"
            )

    @staticmethod
    def _judge(
        request: ModelInstallLoadProbeRequest,
        init: Mapping[str, Any],
        facts: dict[str, Any],
    ) -> None:
        """Return only when the startup line says this tree loaded whole."""
        plugins = init.get("plugins")
        commands = init.get("slash_commands")
        errors = init.get("plugin_errors") or []
        if not (
            isinstance(plugins, list)
            and isinstance(commands, list)
            and isinstance(errors, list)
        ):
            raise _UnreadableError(
                "the startup line is not in the shape this check reads"
            )
        facts["engine_version"] = str(init.get("claude_code_version") or "")
        # An error of a built-in plugin says nothing about the tree; every other one is its own.
        found = tuple(
            f"{e.get('type', 'error')}: {e.get('message', '')}"
            if isinstance(e, dict)
            else str(e)
            for e in errors
            if not (
                isinstance(e, dict) and str(e.get("plugin", "")).endswith("@builtin")
            )
        )
        if found:
            facts["load_errors"] = found
            raise _NotLoadedError(f"the session reported {len(found)} load error(s)")
        name = request.plugin.partition("@")[0]
        tree = os.path.realpath(request.install_path)
        mine = [
            p
            for p in plugins
            if isinstance(p, dict)
            and p.get("name") == name
            and os.path.realpath(str(p.get("path", ""))) == tree
        ]
        if not mine:
            raise _NotLoadedError(f"the session did not list {name} from this tree")
        loaded = str(mine[0].get("version") or "")
        facts["loaded_version"] = loaded
        if facts["installed_version"] and loaded != facts["installed_version"]:
            raise _NotLoadedError(
                f"the session loaded version {loaded or 'none'}, "
                f"the record names {facts['installed_version']}"
            )
        listed = sum(str(c).startswith(f"{name}:") for c in commands)
        facts["listed_commands"] = listed
        ships = any(next(Path(tree).glob(g), None) for g in _COMMAND_GLOBS)
        if ships and not listed:
            raise _NotLoadedError("the tree ships commands and the session listed none")
