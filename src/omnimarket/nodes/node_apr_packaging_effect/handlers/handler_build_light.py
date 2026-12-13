# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Build an isolated APR installation from a matched pair of upstream release wheels."""

import configparser
import json
import os
import shutil
import subprocess
import tempfile
import tomllib
from email import message_from_bytes
from email.message import Message
from pathlib import Path, PurePosixPath
from zipfile import ZipFile

from packaging.utils import canonicalize_name

from omnimarket.nodes.node_apr_packaging_effect.handlers.handler_check_wheels import (
    EXPECTED_CLI as COMMANDS,
)
from omnimarket.nodes.node_apr_packaging_effect.handlers.handler_check_wheels import (
    EXPECTED_NODES as NODES,
)
from omnimarket.nodes.node_apr_packaging_effect.handlers.handler_check_wheels import (
    REQUIRED_FORM_FILES,
    REQUIRED_MCP_FILES,
    REQUIRED_SKILL_FILES,
    SELECTED_SHARED_FILES,
    EntryPointConfig,
    release_requirements,
    require_market_pin,
    selected_source_path,
    verify_wheels,
)
from omnimarket.nodes.node_apr_packaging_effect.models.model_apr_packaging import (
    ModelBuildRequest,
    ModelBuildResult,
)


def wheel_info(
    archive: ZipFile, name: str
) -> tuple[Message, configparser.ConfigParser, str]:
    matches = [p for p in archive.namelist() if p.endswith(".dist-info/METADATA")]
    if len(matches) != 1:
        raise ValueError("Expected one wheel metadata directory")
    metadata = message_from_bytes(archive.read(matches[0]))
    if canonicalize_name(metadata["Name"]) != name:
        raise ValueError(f"Expected a {name} wheel")
    directory = matches[0].rsplit("/", 1)[0]
    entries = EntryPointConfig(interpolation=None)
    entries.read_string(archive.read(f"{directory}/entry_points.txt").decode())
    return metadata, entries, directory


def check_release(
    market: ZipFile, customer: ZipFile, release_config: Path
) -> tuple[Message, configparser.ConfigParser, str, list[str]]:
    meta, entries, directory = wheel_info(market, "omnimarket")
    full, console, _ = wheel_info(customer, "omninode-onex")
    with release_config.open("rb") as stream:
        configured = tomllib.load(stream)["project"]
    if (
        configured["name"] != "omninode-onex"
        or configured["version"] != full["Version"]
    ):
        raise ValueError("Customer wheel does not match the configured release")
    version = meta["Version"]
    require_market_pin(configured["dependencies"], version)
    require_market_pin(full.get_all("Requires-Dist", []), version)
    if console.get("console_scripts", "onex") != "omnibase_core.cli.cli_commands:cli":
        raise ValueError("Upstream onex launcher changed")
    names = set(market.namelist())
    required = set(
        REQUIRED_FORM_FILES
        | REQUIRED_SKILL_FILES
        | REQUIRED_MCP_FILES
        | SELECTED_SHARED_FILES
    )
    problems = []
    for node in NODES:
        for filename in ("contract.yaml", "metadata.yaml"):
            required.add(f"omnimarket/nodes/{node}/{filename}")
    problems.extend(sorted(required - names))
    for group, keys in (("onex.nodes", NODES), ("onex.cli", COMMANDS)):
        for key in sorted(keys):
            value = entries.get(group, key, fallback="")
            if not value:
                problems.append(f"{group}: {key}")
            elif (
                group == "onex.nodes"
                and value.split(":")[0] != f"omnimarket.nodes.{key}"
            ):
                problems.append(f"{group}: unexpected native target for {key}")
    if problems:
        raise ValueError(
            f"omnimarket {version} lacks required APR payload or registration:\n  "
            + "\n  ".join(problems)
        )
    deps = release_requirements(
        meta.get_all("Requires-Dist", []), full.get_all("Requires-Dist", [])
    )
    return meta, entries, directory, deps


def stage(market: ZipFile, customer: ZipFile, dest: Path, release_config: Path) -> None:
    meta, entries, dist_info, deps = check_release(market, customer, release_config)
    for path in market.namelist():
        parts = PurePosixPath(path).parts
        if not parts or not selected_source_path(path):
            continue
        if ".." in parts or "\\" in path:
            raise ValueError("Invalid wheel member path")
        target = dest / "src" / path
        target.parent.mkdir(parents=True, exist_ok=True)
        with market.open(path) as source, target.open("xb") as output:
            shutil.copyfileobj(source, output)
    (dest / "LICENSE").write_bytes(market.read(f"{dist_info}/licenses/LICENSE"))
    quote = json.dumps
    lines = [
        "[build-system]",
        'requires = ["hatchling"]',
        'build-backend = "hatchling.build"',
        "[project]",
        'name = "omninode-apr"',
        f"version = {quote(meta['Version'])}",
        'description = "Isolated native OmniNode APR packaging prototype"',
        f"requires-python = {quote(meta['Requires-Python'])}",
        'license = {file = "LICENSE"}',
        f"dependencies = {quote(deps)}",
        "[project.scripts]",
        'onex = "omnibase_core.cli.cli_commands:cli"',
    ]
    for group, keys in (("onex.nodes", NODES), ("onex.cli", COMMANDS)):
        lines.append(f"[project.entry-points.{quote(group)}]")
        lines.extend(f"{quote(k)} = {quote(entries[group][k])}" for k in sorted(keys))
    if entries.has_section("onex.cli.help"):
        selected_help = {
            name: entries["onex.cli.help"][name]
            for name in COMMANDS
            if name in entries["onex.cli.help"]
        }
        if selected_help:
            lines.append(f"[project.entry-points.{quote('onex.cli.help')}]")
            lines.extend(
                f"{quote(name)} = {quote(selected_help[name])}"
                for name in sorted(selected_help)
            )
    lines += ["[tool.hatch.build.targets.wheel]", 'packages = ["src/omnimarket"]']
    (dest / "pyproject.toml").write_text("\n".join(lines) + "\n")


class HandlerBuildAprWheel:
    """Build and verify the light wheel before creating its output file."""

    def handle(self, request: ModelBuildRequest) -> ModelBuildResult:
        with tempfile.TemporaryDirectory(prefix="apr-wheel-") as temp:
            root = Path(temp)
            with (
                ZipFile(request.market) as market,
                ZipFile(request.customer) as customer,
            ):
                stage(market, customer, root, request.release_config)
            out = root / "dist"
            subprocess.run(
                ["uv", "build", "--wheel", "--out-dir", str(out), str(root)], check=True
            )
            (wheel,) = out.glob("*.whl")
            verify_wheels(request.market, request.customer, wheel)
            request.output_dir.mkdir(parents=True, exist_ok=True)
            with (
                tempfile.NamedTemporaryFile(dir=request.output_dir) as dest,
                wheel.open("rb") as src,
            ):
                shutil.copyfileobj(src, dest)
                dest.flush()
                os.link(dest.name, request.output_dir / wheel.name)
            return ModelBuildResult(wheel=request.output_dir / wheel.name)
