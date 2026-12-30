# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Place the Claude plugin configuration the remote-lane runner reads, from the plugin tree the image carries (OMN-28006).

    python -m omnimarket.nodes.node_lane_fill_tick_effect.runtime_place_claude_config \\
        --marketplace-source <repo root in the image> --marketplace <name> --repository <owner/repo> --origin-url <url> \\
        --pins <pins file> --pins-key <key> --plugin <name> [--plugin <name> ...] [--claude-dir <dir>]

The runner places a lane in two reads of the launching host's ``~/.claude``: the placement check wants ``settings.json``,
``plugins/known_marketplaces.json`` and ``plugins/installed_plugins.json``, and the plugin step resolves every enabled plugin to a
GitHub repository and a commit through the marketplace checkout (a git checkout of a GitHub repository holding
``.claude-plugin/marketplace.json``) and the install record's ``gitCommitSha``. A pod has none of them, and the image carries the
plugin repository as a plain tree with its commit recorded in the image's pins file.

This step writes exactly those four things and nothing else: the marketplace checkout (the tree's ``.claude-plugin`` and
``plugins``, committed under a ``git init`` whose ``origin`` is the GitHub repository), the enabled plugins, the marketplace record
and the install record naming the PINNED commit, so a lane ships the commit the image was built from and a lab host fetches it
from GitHub by that sha. No credential, host file or plugin cache is written, and no host's configuration is copied.

Prints ``CLAUDE-CONFIG PLACED <claude dir> <marketplace>@<sha12> <plugins>`` or ``CLAUDE-CONFIG REFUSED <kind>: <detail>``.
Exit 0: the configuration is in place. Exit 78: the tree, the pins or the arguments cannot be served.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.handlers.handler_packaged_contract_loader import (
    load_packaged_contract_section,
)
from omnimarket.handlers.process_environment import process_environment

EXIT_UNSERVABLE = 78
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*$")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
#: The parts of the plugin repository a marketplace checkout needs: its manifest and the plugin directories it names.
CHECKOUT_PARTS = (".claude-plugin", "plugins")
GIT_IDENTITY = (
    "-c",
    "user.name=onex-fill-tick",
    "-c",
    "user.email=onex-fill-tick@invalid",
)


class ClaudeConfigError(ValueError):
    """The configuration cannot be placed from this tree and these pins."""


def pinned_commit(pins: Path, key: str) -> str:
    """The commit the image's pins file records for ``key``; a value that is not a full commit is refused."""
    try:
        recorded: Any = json.loads(pins.read_text(encoding="utf-8")).get(key)
    except (OSError, ValueError, AttributeError) as exc:
        raise ClaudeConfigError(f"pins: {pins} is unreadable: {exc}") from exc
    if not isinstance(recorded, str) or not SHA_RE.match(recorded):
        raise ClaudeConfigError(f"pins: {pins} holds no full commit under {key!r}")
    return recorded


def _manifest(source: Path) -> dict[str, Any]:
    try:
        manifest: Any = json.loads(
            (source / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8")
        )
    except (OSError, ValueError) as exc:
        raise ClaudeConfigError(
            f"marketplace-source: {source} holds no readable .claude-plugin/marketplace.json: {exc}"
        ) from exc
    if not isinstance(manifest, dict):
        raise ClaudeConfigError(
            f"marketplace-source: {source}/.claude-plugin/marketplace.json is not an object"
        )
    return manifest


def _plugin_version(source: Path, relative: str) -> str:
    try:
        version = json.loads(
            (source / relative / ".claude-plugin" / "plugin.json").read_text(
                encoding="utf-8"
            )
        ).get("version")
    except (OSError, ValueError, AttributeError):
        version = None
    return version if isinstance(version, str) and version else "unknown"


def _git_timeout_s() -> float:
    """The bound on one git call, from the node contract's ``timeouts`` section (OMN-28038)."""
    timeouts = cast(
        "Mapping[str, float]",
        load_packaged_contract_section("node_lane_fill_tick_effect", "timeouts"),
    )
    return float(timeouts["git_s"])


def _git(checkout: Path, *args: str) -> None:
    done = subprocess.run(
        [
            "git",
            "-C",
            str(checkout),
            *GIT_IDENTITY,
            "-c",
            "commit.gpgsign=false",
            *args,
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=_git_timeout_s(),
        env=scrub_git_location_env(process_environment()),
    )
    if done.returncode != 0:
        raise ClaudeConfigError(
            f"git {args[0]}: rc={done.returncode} {(done.stdout + done.stderr).strip()[-200:]}"
        )


def _write_json(path: Path, document: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")


def place_claude_config(
    source: Path,
    claude_dir: Path,
    marketplace: str,
    repository: str,
    origin_url: str,
    commit: str,
    plugins: Sequence[str],
    now: datetime,
) -> Path:
    """Write the marketplace checkout, ``settings.json`` and the two plugin records under ``claude_dir``; return the checkout."""
    if not NAME_RE.match(marketplace) or not SLUG_RE.match(repository) or not plugins:
        raise ClaudeConfigError(
            "arguments: need a marketplace name, an owner/repo and at least one plugin"
        )
    manifest = _manifest(source)
    if manifest.get("name") != marketplace:
        raise ClaudeConfigError(
            f"marketplace-source: the manifest is named {manifest.get('name')!r}, not {marketplace!r}"
        )
    sources = {
        row.get("name"): row.get("source")
        for row in manifest.get("plugins") or []
        if isinstance(row, dict)
    }
    relatives: dict[str, str] = {}
    for plugin in plugins:
        relative = sources.get(plugin)
        if (
            not isinstance(relative, str)
            or ".." in relative.split("/")
            or not (source / relative).is_dir()
        ):
            raise ClaudeConfigError(
                f"marketplace-source: {plugin!r} has no relative source directory in {marketplace!r}"
            )
        relatives[plugin] = relative

    checkout = claude_dir / "plugins" / "marketplaces" / marketplace
    if checkout.exists():
        shutil.rmtree(checkout)
    checkout.mkdir(parents=True)
    for part in CHECKOUT_PARTS:
        if (source / part).is_dir():
            shutil.copytree(source / part, checkout / part)
    _git(checkout, "init", "-q", "-b", "main")
    _git(checkout, "remote", "add", "origin", origin_url)
    _git(checkout, "add", "-A")
    _git(checkout, "commit", "-q", "-m", f"{marketplace} tree of {commit}")

    stamp = now.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    _write_json(
        claude_dir / "settings.json",
        {"enabledPlugins": {f"{plugin}@{marketplace}": True for plugin in plugins}},
    )
    _write_json(
        claude_dir / "plugins" / "known_marketplaces.json",
        {
            marketplace: {
                "source": {"source": "github", "repo": repository},
                "installLocation": str(checkout),
                "lastUpdated": stamp,
            }
        },
    )
    _write_json(
        claude_dir / "plugins" / "installed_plugins.json",
        {
            "version": 2,
            "plugins": {
                f"{plugin}@{marketplace}": [
                    {
                        "scope": "user",
                        "installPath": str((checkout / relatives[plugin]).resolve()),
                        "version": _plugin_version(source, relatives[plugin]),
                        "installedAt": stamp,
                        "lastUpdated": stamp,
                        "gitCommitSha": commit,
                    }
                ]
                for plugin in plugins
            },
        },
    )
    return checkout


def main(argv: Sequence[str] | None = None, *, now: datetime | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="node_lane_fill_tick_effect.runtime_place_claude_config",
        description=__doc__,
    )
    parser.add_argument("--marketplace-source", required=True, type=Path)
    parser.add_argument("--marketplace", required=True)
    parser.add_argument("--repository", required=True, help="owner/repo on GitHub")
    parser.add_argument(
        "--origin-url",
        required=True,
        help="the repository's clone URL, the checkout's origin (the runner resolves a plugin to its GitHub repository through it)",
    )
    parser.add_argument("--pins", required=True, type=Path)
    parser.add_argument("--pins-key", required=True)
    parser.add_argument("--plugin", required=True, action="append")
    parser.add_argument(
        "--claude-dir",
        type=Path,
        default=Path("~/.claude").expanduser(),
        help="the pod's Claude configuration directory (default ~/.claude, where the runner reads it)",
    )
    args = parser.parse_args(list(sys.argv[1:] if argv is None else argv))
    try:
        commit = pinned_commit(args.pins, args.pins_key)
        checkout = place_claude_config(
            args.marketplace_source,
            args.claude_dir,
            args.marketplace,
            args.repository,
            args.origin_url,
            commit,
            args.plugin,
            now or datetime.now(UTC),
        )
    except (ClaudeConfigError, OSError, subprocess.SubprocessError) as exc:
        sys.stdout.write(
            f"CLAUDE-CONFIG REFUSED config-unservable: {type(exc).__name__}: {exc}"[
                :400
            ]
            + "\n"
        )
        return EXIT_UNSERVABLE
    sys.stdout.write(
        f"CLAUDE-CONFIG PLACED {args.claude_dir} {args.marketplace}@{commit[:12]} "
        f"{','.join(args.plugin)} checkout={checkout}\n"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
