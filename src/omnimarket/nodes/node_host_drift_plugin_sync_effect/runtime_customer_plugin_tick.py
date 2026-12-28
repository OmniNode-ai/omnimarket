# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One hourly tick keeping the customer plugin at its marketplace version (OMN-26902)."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from omnimarket.nodes.node_host_drift_plugin_sync_effect.handlers.handler_plugin_sync import (
    HandlerHostDriftPluginSync,
    SubprocessPluginSyncGit,
    load_settings,
)
from omnimarket.nodes.node_host_drift_plugin_sync_effect.models.model_plugin_sync import (
    EnumPluginSyncOutcome,
    ModelPluginSyncRequest,
    ModelScheduledPlugin,
)


class _IndeterminateError(Exception):
    pass


def _write_atomically(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    held = path.with_suffix(path.suffix + ".tmp")
    held.write_text(text, encoding="utf-8")
    held.replace(path)


def _git(clone: Path, *args: str) -> str:
    code, out = SubprocessPluginSyncGit().run(["git", "-C", str(clone), *args])
    if code:
        raise _IndeterminateError(
            f"git {' '.join(args)} failed ({code}): {out.strip()[-300:]}"
        )
    return out


def _settings() -> ModelScheduledPlugin:
    try:
        scheduled = load_settings().scheduled_plugin
    except (OSError, yaml.YAMLError, ValidationError) as exc:
        raise _IndeterminateError(f"cannot read the node overlay: {exc}") from exc
    if scheduled is None:
        raise _IndeterminateError("the node overlay has no scheduled_plugin block")
    return scheduled


def _declared(settings: ModelScheduledPlugin, clone: Path) -> tuple[str, str, str]:
    plugin, sep, marketplace = settings.name.partition("@")
    if not sep or not plugin or not marketplace:
        raise _IndeterminateError(
            f"scheduled_plugin name is not plugin@marketplace: {settings.name}"
        )
    ref = _git(clone, "symbolic-ref", "--short", "refs/remotes/origin/HEAD").strip()
    ref = ref.removeprefix("origin/")
    if not ref:
        raise _IndeterminateError("origin/HEAD does not resolve to a branch")
    _git(clone, "fetch", "--quiet", "origin", ref)
    try:
        data: Any = json.loads(
            _git(clone, "show", f"origin/{ref}:{settings.marketplace_path}")
        )
    except json.JSONDecodeError as exc:
        raise _IndeterminateError(f"marketplace JSON is invalid: {exc}") from exc
    if not isinstance(data, dict) or data.get("name") != marketplace:
        raise _IndeterminateError(
            "marketplace top-level name does not match scheduled_plugin"
        )
    plugins = data.get("plugins")
    if not isinstance(plugins, list):
        raise _IndeterminateError("marketplace has no plugins list")
    for entry in plugins:
        if isinstance(entry, dict) and entry.get("name") == plugin:
            version, source = entry.get("version"), entry.get("source")
            if (
                not isinstance(version, str)
                or not version
                or not isinstance(source, str)
                or not source
            ):
                raise _IndeterminateError(
                    f"marketplace entry for {plugin} lacks version/source"
                )
            return (
                ref,
                version,
                source.removeprefix("./").rstrip("/") + "/.claude-plugin/plugin.json",
            )
    raise _IndeterminateError(f"marketplace has no entry for {plugin}")


def main(
    argv: list[str] | None = None,
    handler: HandlerHostDriftPluginSync | None = None,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--omni-home", dest="registry_root", required=True, type=Path)
    parser.add_argument("--state-dir", required=True, type=Path)
    args = parser.parse_args(argv)
    ran_at = datetime.now(UTC).isoformat()
    try:
        settings = _settings()
        clone = args.registry_root / settings.registry_clone
        ref, declared_version, manifest_path = _declared(settings, clone)
        syncer = handler if handler is not None else HandlerHostDriftPluginSync()
        result = syncer.handle(
            ModelPluginSyncRequest(
                name=settings.name,
                home=str(Path(settings.home).expanduser()),
                clone_path=str(clone),
                ref=ref,
                manifest_path=manifest_path,
                fetch=False,
            )
        )
    except (_IndeterminateError, ValidationError, OSError, ValueError) as exc:
        sys.stderr.write(f"INDETERMINATE: {exc}\n")
        _write_atomically(
            args.state_dir / "last-run.json",
            json.dumps({"ran_at": ran_at, "exit_code": 3, "indeterminate": str(exc)}),
        )
        return 3
    code = (
        0
        if result.outcome
        in {EnumPluginSyncOutcome.APPLIED, EnumPluginSyncOutcome.ALREADY_AT_TIP}
        else 1
    )
    _write_atomically(
        args.state_dir / "last-run.json",
        json.dumps(
            {
                "ran_at": ran_at,
                "exit_code": code,
                "ref": ref,
                "declared_version": declared_version,
                "result": result.model_dump(mode="json"),
            }
        ),
    )
    sys.stdout.write(f"{result.outcome}: {result.detail}\n")
    return code


if __name__ == "__main__":
    sys.exit(main())
