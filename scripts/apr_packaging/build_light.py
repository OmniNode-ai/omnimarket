# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Build an isolated APR installation from a matched pair of upstream release wheels."""

import argparse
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
from zipfile import BadZipFile, ZipFile

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

from scripts.apr_packaging.check_wheels import EXPECTED_CLI as COMMANDS
from scripts.apr_packaging.check_wheels import EXPECTED_NODES as NODES
from scripts.apr_packaging.check_wheels import (
    REQUIRED_FORM_FILES,
    require_market_pin,
    verify_wheels,
)

RELEASE_CONFIG = (
    Path(__file__).resolve().parents[2] / "packages/omninode-onex/pyproject.toml"
)


class EntryPointConfig(configparser.ConfigParser):
    def optionxform(self, optionstr: str) -> str:
        return optionstr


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
    pins = {}
    for decl in full.get_all("Requires-Dist", []):
        req = Requirement(decl)
        pins[canonicalize_name(req.name)] = req
    if console.get("console_scripts", "onex") != "omnibase_core.cli.cli_commands:cli":
        raise ValueError("Upstream onex launcher changed")
    names = set(market.namelist())
    required = set(REQUIRED_FORM_FILES)
    for node in NODES:
        for filename in ("contract.yaml", "metadata.yaml"):
            required.add(f"omnimarket/nodes/{node}/{filename}")
    problems = sorted(required - names)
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
    # Retain all declared runtime dependencies for the prototype. Substitute exact
    # customer pins only for unconditional, compatible requirements.
    deps = []
    for raw in meta.get_all("Requires-Dist", []):
        req = Requirement(raw)
        if req.marker and "extra" in str(req.marker):
            continue
        pin = pins.get(canonicalize_name(req.name))
        if pin and not req.extras and not req.marker:
            spec = list(pin.specifier)
            if (
                len(spec) != 1
                or spec[0].operator != "=="
                or pin.marker
                or not req.specifier.contains(spec[0].version, prereleases=True)
            ):
                raise ValueError(f"Customer pin conflicts with {req}")
            raw = str(pin)
        deps.append(raw)
    return meta, entries, directory, deps


def stage(market: ZipFile, customer: ZipFile, dest: Path, release_config: Path) -> None:
    meta, entries, dist_info, deps = check_release(market, customer, release_config)
    for path in market.namelist():
        parts = PurePosixPath(path).parts
        if not parts or parts[0] != "omnimarket" or path.endswith("/"):
            continue
        if len(parts) >= 4 and parts[1] == "nodes" and parts[2] not in NODES:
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
    lines += ["[tool.hatch.build.targets.wheel]", 'packages = ["src/omnimarket"]']
    (dest / "pyproject.toml").write_text("\n".join(lines) + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("market", type=Path)
    parser.add_argument("customer", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--release-config",
        type=Path,
        default=RELEASE_CONFIG,
        help="customer release pyproject.toml (defaults to packages/omninode-onex/pyproject.toml)",
    )
    args = parser.parse_args()
    try:
        with tempfile.TemporaryDirectory(prefix="apr-wheel-") as temp:
            root = Path(temp)
            with ZipFile(args.market) as market, ZipFile(args.customer) as customer:
                stage(market, customer, root, args.release_config)
            out = root / "dist"
            subprocess.run(
                ["uv", "build", "--wheel", "--out-dir", str(out), str(root)], check=True
            )
            (wheel,) = out.glob("*.whl")
            verify_wheels(args.market, args.customer, wheel)
            args.out.mkdir(parents=True, exist_ok=True)
            with (
                tempfile.NamedTemporaryFile(dir=args.out) as dest,
                wheel.open("rb") as src,
            ):
                shutil.copyfileobj(src, dest)
                dest.flush()
                os.link(dest.name, args.out / wheel.name)
            print(args.out / wheel.name)
    except (
        ValueError,
        OSError,
        KeyError,
        BadZipFile,
        subprocess.CalledProcessError,
    ) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
