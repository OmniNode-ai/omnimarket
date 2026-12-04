"""Build a labeled local APR source candidate; never claims published provenance."""

import hashlib
import json
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import click

from omnimarket.nodes.node_apr_packaging_effect.handlers.handler_check_wheels import (
    EXPECTED_CLI,
    EXPECTED_NODES,
    REQUIRED_FORM_FILES,
    REQUIRED_MCP_FILES,
    REQUIRED_SKILL_FILES,
    SELECTED_SHARED_FILES,
    release_requirements,
    selected_source_path,
)


@click.command()
@click.option(
    "--source",
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    required=True,
)
@click.option("--out", type=click.Path(file_okay=False, path_type=Path), required=True)
@click.option("--version", required=True, help="PEP 440 local candidate version.")
def main(source: Path, out: Path, version: str) -> None:
    """Build a local wheel from the same package selection used by the release builder."""
    root = source.resolve()
    out = out.resolve()
    project = tomllib.loads((root / "pyproject.toml").read_text())["project"]
    if not version.startswith(project["version"] + "+local."):
        raise SystemExit("candidate version must use the source project base version")
    stage = out / "stage"
    if stage.exists():
        raise SystemExit("candidate stage already exists")
    stage.mkdir(parents=True)
    package_root = root / "src/omnimarket"
    copied = []
    for p in package_root.rglob("*"):
        if not p.is_file() or "__pycache__" in p.parts or p.suffix in (".pyc", ".pyo"):
            continue
        relative = p.relative_to(root / "src")
        if not selected_source_path(relative.as_posix()):
            continue
        target = stage / "src" / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(p, target)
        copied.append(relative.as_posix())
    required = set(
        REQUIRED_FORM_FILES
        | REQUIRED_SKILL_FILES
        | REQUIRED_MCP_FILES
        | SELECTED_SHARED_FILES
    )
    for node in EXPECTED_NODES:
        required.update(
            f"omnimarket/nodes/{node}/{f}" for f in ("contract.yaml", "metadata.yaml")
        )
    if missing := required - set(copied):
        raise SystemExit(f"missing required source {sorted(missing)}")
    lock = tomllib.loads((root / "uv.lock").read_text())
    required_pins = {
        "omnibase-core",
        "omnibase-infra",
        "omnibase-spi",
        "omninode-memory",
        "mcp",
        "psutil",
    }
    locked = {
        p["name"]: p["version"] for p in lock["package"] if p["name"] in required_pins
    }
    if set(locked) != required_pins:
        raise SystemExit("lock lacks one or more required runtime dependencies")
    deps = release_requirements(
        project["dependencies"],
        [f"{name}=={version}" for name, version in sorted(locked.items())],
    )
    entries = project["entry-points"]
    for group, names in (("onex.nodes", EXPECTED_NODES), ("onex.cli", EXPECTED_CLI)):
        if missing_entries := names - set(entries[group]):
            raise SystemExit(f"missing {group} entries: {missing_entries}")
    shutil.copyfile(root / "LICENSE", stage / "LICENSE")
    version = version
    q = json.dumps
    lines = [
        "[build-system]",
        'requires = ["hatchling"]',
        'build-backend = "hatchling.build"',
        "[project]",
        'name = "omninode-apr"',
        f"version = {q(version)}",
        'description = "Local source candidate; not a published release"',
        f"requires-python = {q(project['requires-python'])}",
        'license = {file = "LICENSE"}',
        f"dependencies = {q(deps)}",
        "[project.scripts]",
        'onex = "omnibase_core.cli.cli_commands:cli"',
    ]
    for group, names in (("onex.nodes", EXPECTED_NODES), ("onex.cli", EXPECTED_CLI)):
        lines.append(f"[project.entry-points.{q(group)}]")
        lines.extend(f"{q(name)} = {q(entries[group][name])}" for name in sorted(names))
    help_entries = entries.get("onex.cli.help", {})
    selected_help = {
        name: help_entries[name] for name in EXPECTED_CLI if name in help_entries
    }
    if selected_help:
        lines.append(f"[project.entry-points.{q('onex.cli.help')}]")
        lines.extend(
            f"{q(name)} = {q(selected_help[name])}" for name in sorted(selected_help)
        )
    lines += ["[tool.hatch.build.targets.wheel]", 'packages = ["src/omnimarket"]']
    (stage / "pyproject.toml").write_text("\n".join(lines) + "\n")
    dist = out / "dist"
    dist.mkdir()
    subprocess.run(
        [sys.executable, "-m", "hatchling", "build", "-t", "wheel", "-d", str(dist)],
        cwd=stage,
        check=True,
    )
    wheel = next(dist.glob("*.whl"))
    manifest = {
        "identity": "unpublished local source candidate; not a release match",
        "version": version,
        "wheel": str(wheel),
        "sha256": hashlib.sha256(wheel.read_bytes()).hexdigest(),
        "wheel_bytes": wheel.stat().st_size,
        "source_file_count": len(copied),
        "requirements": deps,
        "lock_sha256": hashlib.sha256((root / "uv.lock").read_bytes()).hexdigest(),
        "project_sha256": hashlib.sha256(
            (root / "pyproject.toml").read_bytes()
        ).hexdigest(),
        "lock_versions": locked,
        "source_hashes": {
            n: hashlib.sha256((stage / "src" / n).read_bytes()).hexdigest()
            for n in sorted(copied)
        },
    }
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    sys.stdout.write(
        json.dumps(
            {k: v for k, v in manifest.items() if k != "source_hashes"}, indent=2
        )
        + "\n"
    )


if __name__ == "__main__":
    main()
