# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Resolve in-memory skill callers from the distribution selected by this tree."""

from __future__ import annotations

import ast
import base64
import hashlib
import json
import re
import tomllib
from importlib import metadata

import yaml
from omnibase_infra.cli.model_skill_mapping_registry import ModelSkillMappingRegistry


def _locked(
    name: str, source: dict[str, str], version: str, git: str
) -> metadata.Distribution:
    """Do not borrow an installed route from a different lock or git revision."""
    (dist,) = metadata.distributions(name=name)
    direct = json.loads(dist.read_text("direct_url.json") or "{}")
    vcs = direct["vcs_info"]
    commit = vcs["commit_id"]
    ref = f"{source['git']}?tag={source['tag']}#{commit}"
    if not (
        dist.version == version
        and vcs["vcs"] == "git"
        and re.fullmatch("[a-f0-9]{40}", commit)
        and direct["url"] == source["git"]
        and vcs["requested_revision"] == source["tag"]
        and git == ref
    ):
        raise ValueError("Installed skill source disagrees with selected checkout")
    return dist


def _recorded(dist: metadata.Distribution, suffix: str) -> str:
    """Check the installed file against its wheel RECORD before reading it."""
    (entry,) = (f for f in dist.files or () if str(f).endswith(suffix))
    data = entry.read_binary()
    digest = (
        base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
    )
    if entry.hash is None or entry.hash.mode != "sha256" or entry.hash.value != digest:
        raise ValueError("Installed skill source does not match its distribution")
    return data.decode()


def _installed(
    project: str, lock: str
) -> tuple[metadata.Distribution, metadata.Distribution]:
    packages = tomllib.loads(lock)["package"]
    sources = tomllib.loads(project)["tool"]["uv"]["sources"]
    (market,) = (p for p in packages if p["name"] == "omnimarket")
    direct = {d["name"] for d in market["dependencies"]}

    def resolve(name: str) -> metadata.Distribution:
        if name not in direct:
            raise ValueError("Unreachable skill dependency")
        (package,) = (p for p in packages if p["name"] == name)
        return _locked(
            name, sources[name], package["version"], package["source"]["git"]
        )

    return resolve("omnibase-infra"), resolve("omnibase-core")


def _dispatches(source: str) -> bool:
    """Require the mapping to supply the exact node, contract and backend."""
    (dispatcher,) = (
        fn
        for fn in ast.parse(source).body
        if isinstance(fn, ast.FunctionDef) and fn.name == "run_skill_by_name"
    )
    assignments = {
        ast.unparse(stmt.targets[0]): stmt.value
        for stmt in dispatcher.body
        if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1
    }
    send = assignments["exit_code"]
    if not isinstance(send, ast.Call) or ast.unparse(send.func) != "run_receipt_mode":
        return False
    arguments = {kw.arg: ast.unparse(kw.value) for kw in send.keywords}
    return (
        ast.unparse(assignments["registry"]) == "load_skill_registry()"
        and ast.unparse(assignments["mapping"]) == "registry.get(skill_name)"
        and ast.unparse(assignments["contract_path"])
        == "_resolve_packaged_contract(mapping.node_name)"
        and arguments.get("node_name") == "mapping.node_name"
        and arguments.get("contract_path") == "contract_path"
        and arguments.get("backend_overrides") == "{'event_bus': mapping.event_bus}"
        and "runtime_factory" not in arguments
    )


def local_skill_nodes(project: str, lock: str) -> set[str]:
    """Resolve the registered in-memory skill targets against installed packages."""
    infra, core = _installed(project, lock)
    _recorded(infra, ".dist-info/entry_points.txt")
    (skill,) = metadata.entry_points(group="onex.cli", name="skill")
    if (
        skill.dist is None
        or skill.dist.name != infra.name
        or skill.value != "omnibase_infra.cli.cli_skill:run_skill_by_name"
    ):
        return set()
    _recorded(infra, "omnibase_infra/models/cli/model_skill_mapping.py")
    _recorded(infra, "omnibase_infra/cli/contract_registry.py")
    cli = _recorded(infra, "omnibase_infra/cli/cli_skill.py")
    receipt = _recorded(infra, "omnibase_infra/cli/receipt_mode.py")
    runtime = _recorded(core, "omnibase_core/runtime/runtime_local.py")
    if not (
        _dispatches(cli)
        and "await super()._run_event_driven(bus)" in receipt
        and "runtime = (runtime_factory or _runtime_factory(phase_stopwatch))("
        in receipt
        and "workflow_result = runtime.run()" in receipt
        and re.search(r"await bus\.publish\(\s*subscribe_topics\[0\],", runtime)
    ):
        return set()
    registry = ModelSkillMappingRegistry.model_validate(
        yaml.safe_load(_recorded(infra, "omnibase_infra/cli/skill_mapping.yaml"))
    )
    installed: dict[str, list[str]] = {}
    for entry in metadata.entry_points(group="onex.nodes"):
        installed.setdefault(entry.name, []).append(entry.value)
    return {
        item.node_name
        for item in registry.skills
        if item.event_bus == "inmemory"
        # A remote_dispatch skill goes to a deployed lane, not to RuntimeLocal here.
        and item.remote_dispatch is None
        and installed.get(item.node_name) == [f"omnimarket.nodes.{item.node_name}"]
    }
