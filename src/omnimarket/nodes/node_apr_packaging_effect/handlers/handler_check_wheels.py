# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Offline verification for the full, customer, and lightweight APR wheels.

This checks wheel metadata and payloads only. It does not install packages,
resolve dependencies, import modules, or contact an index.
"""

from __future__ import annotations

import configparser
import zipfile
from collections.abc import Iterable
from dataclasses import dataclass
from email.message import Message
from email.parser import BytesParser
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

from omnimarket.nodes.node_apr_packaging_effect.models.model_apr_packaging import (
    ModelCheckRequest,
    ModelCheckResult,
)

CORE_NAME = "omnibase-core"
FULL_NAME = "omnimarket"
CUSTOMER_NAME = "omninode-onex"
SLIM_NAME = "omninode-apr"
NODE_GROUP = "onex.nodes"
CLI_GROUP = "onex.cli"
CLI_HELP_GROUP = "onex.cli.help"
CONSOLE_GROUP = "console_scripts"
EXPECTED_NODES = frozenset(
    {
        "node_agent_performance_review_start_orchestrator",
        "node_agent_performance_review_finish_orchestrator",
        "node_agent_performance_review_store_effect",
        "node_agent_performance_review_form_effect",
        "node_mcp_server_effect",
    }
)
EXPECTED_CLI = frozenset({"performance-review", "mcp-server"})
FORBIDDEN_SLIM_DEPENDENCIES = frozenset({FULL_NAME, CUSTOMER_NAME})
FORM_NODE = "node_agent_performance_review_form_effect"
FORM_ROOT = f"omnimarket/nodes/{FORM_NODE}"
REQUIRED_FORM_FILES = frozenset(
    {
        f"{FORM_ROOT}/page/index.html",
        f"{FORM_ROOT}/page/styles.css",
        "omnimarket/models/agent_performance_review/secret_patterns.yaml",
    }
)
REQUIRED_SKILL_FILES = frozenset(
    {
        "omnimarket/adapters/codex/skills/agent-performance-review/SKILL.md",
        "omnimarket/adapters/claude_code/agent-performance-review_SKILL.md",
    }
)
REQUIRED_MCP_FILES = frozenset(
    {
        "omnimarket/nodes/node_mcp_server_effect/runtime_local_mcp.py",
        "omnimarket/nodes/node_mcp_server_effect/local_profiles.yaml",
    }
)
RESOLVER_NODE_ROOT = "omnimarket/nodes/node_overlay_roots_resolve_effect"
REQUIRED_RESOLVER_FILES = frozenset(
    {
        "omnimarket/handlers/node_overlay_reader.py",
        "omnimarket/handlers/node_overlay_resolved_roots.py",
        "omnimarket/models/overlay_roots/__init__.py",
        "omnimarket/models/overlay_roots/model_overlay_roots.py",
        f"{RESOLVER_NODE_ROOT}/__init__.py",
        f"{RESOLVER_NODE_ROOT}/contract.yaml",
        f"{RESOLVER_NODE_ROOT}/adapters/__init__.py",
        f"{RESOLVER_NODE_ROOT}/adapters/filesystem_probe.py",
        f"{RESOLVER_NODE_ROOT}/handlers/__init__.py",
        f"{RESOLVER_NODE_ROOT}/handlers/handler_overlay_roots_resolve.py",
        f"{RESOLVER_NODE_ROOT}/protocols/__init__.py",
        f"{RESOLVER_NODE_ROOT}/protocols/protocol_overlay_roots_probe.py",
    }
)
MCP_CLI_MODULE = "omnimarket.nodes.node_mcp_server_effect.runtime_local_mcp"
SELECTED_SHARED_FILES = (
    frozenset(
        {
            "omnimarket/__init__.py",
            "omnimarket/nodes/__init__.py",
            "omnimarket/models/__init__.py",
            "omnimarket/models/model_cli_help_lines.py",
            "omnimarket/protocols/__init__.py",
            "omnimarket/handlers/__init__.py",
            "omnimarket/handlers/container/__init__.py",
            "omnimarket/handlers/container/container_overlay_dependencies.py",
            "omnimarket/protocols/protocol_agent_performance_review_form_host.py",
            "omnimarket/protocols/protocol_agent_performance_review_store.py",
            "omnimarket/protocols/protocol_call_deadline.py",
            "omnimarket/protocols/protocol_overlay_document.py",
            "omnimarket/protocols/protocol_process_environment.py",
            "omnimarket/adapters/__init__.py",
        }
    )
    | REQUIRED_SKILL_FILES
    | REQUIRED_RESOLVER_FILES
)
SELECTED_SHARED_PREFIXES = ("omnimarket/models/agent_performance_review/",)


def selected_source_path(path: str) -> bool:
    """Select the identical explicit payload from a release or source checkout."""
    parts = path.split("/")
    if any(part.startswith(".") or part == "__pycache__" for part in parts):
        return False
    if path.endswith((".pyc", ".pyo", "/")):
        return False
    if path in SELECTED_SHARED_FILES or path.startswith(SELECTED_SHARED_PREFIXES):
        return True
    return (
        len(parts) >= 4
        and parts[:2] == ["omnimarket", "nodes"]
        and parts[2] in EXPECTED_NODES
    )


EXPECTED_CLI_MODULES = {
    "performance-review": "omnimarket.nodes.node_agent_performance_review_form_effect.cli",
    "mcp-server": MCP_CLI_MODULE,
}
EXPECTED_CLI_TARGETS = {
    "performance-review": (
        "omnimarket.nodes.node_agent_performance_review_form_effect.cli:"
        "performance_review_group"
    ),
    "mcp-server": f"{MCP_CLI_MODULE}:mcp_server_group",
}


class VerificationError(ValueError):
    """Raised when an artifact does not meet the APR wheel contract."""


@dataclass(frozen=True)
class Wheel:
    path: Path
    name: str
    version: str
    metadata: Message
    members: frozenset[str]
    entry_points: dict[str, dict[str, str]]


def require_market_pin(requirements: Iterable[str], version: str) -> None:
    parsed = (Requirement(item) for item in requirements)
    pins = [req for req in parsed if canonicalize_name(req.name) == FULL_NAME]
    if len(pins) == 1:
        pin = pins[0]
        if not pin.extras and not pin.marker and str(pin.specifier) == f"=={version}":
            return
    raise VerificationError(
        f"Expected exact omnimarket=={version} requirement, found {pins}"
    )


class EntryPointConfig(configparser.ConfigParser):
    def optionxform(self, optionstr: str) -> str:
        return optionstr


def _entry_points(content: bytes | None, wheel_path: Path) -> dict[str, dict[str, str]]:
    if content is None:
        return {}
    parser = EntryPointConfig(interpolation=None, strict=True)
    try:
        parser.read_string(content.decode("utf-8"))
    except (UnicodeDecodeError, configparser.Error) as exc:
        raise VerificationError(
            f"Invalid entry_points.txt in {wheel_path}: {exc}"
        ) from exc
    return {
        group: {name: value.strip() for name, value in parser.items(group)}
        for group in parser.sections()
    }


def read_wheel(path: str | Path) -> Wheel:
    wheel_path = Path(path)
    if wheel_path.suffix != ".whl":
        raise VerificationError(f"Expected a .whl file: {wheel_path}")
    try:
        with zipfile.ZipFile(wheel_path) as archive:
            members = frozenset(
                item.filename for item in archive.infolist() if not item.is_dir()
            )
            metadata_paths = [
                name for name in members if name.endswith(".dist-info/METADATA")
            ]
            if len(metadata_paths) != 1:
                raise VerificationError(
                    f"{wheel_path} must contain exactly one .dist-info/METADATA; "
                    f"found {len(metadata_paths)}"
                )
            metadata_path = metadata_paths[0]
            raw = BytesParser().parsebytes(archive.read(metadata_path))
            dist_info = metadata_path.rsplit("/", 1)[0]
            ep_path = f"{dist_info}/entry_points.txt"
            ep_content = archive.read(ep_path) if ep_path in members else None
    except (OSError, zipfile.BadZipFile) as exc:
        raise VerificationError(f"Cannot read wheel {wheel_path}: {exc}") from exc

    name = raw.get("Name")
    version = raw.get("Version")
    if not name or not version:
        raise VerificationError(f"Missing Name or Version in {wheel_path} metadata")
    return Wheel(
        path=wheel_path,
        name=canonicalize_name(name),
        version=version,
        metadata=raw,
        members=members,
        entry_points=_entry_points(ep_content, wheel_path),
    )


def _require_name(wheel: Wheel, expected: str) -> None:
    if wheel.name != canonicalize_name(expected):
        raise VerificationError(
            f"Expected distribution {expected!r}, found {wheel.name!r} in {wheel.path}"
        )


def _group(wheel: Wheel, group: str) -> dict[str, str]:
    return wheel.entry_points.get(group, {})


def _dependencies(wheel: Wheel) -> list[str]:
    return list(wheel.metadata.get_all("Requires-Dist", []))


def _customer_pins(customer: Iterable[str]) -> dict[str, Requirement]:
    pins: dict[str, Requirement] = {}
    for pin in map(Requirement, customer):
        name = canonicalize_name(pin.name)
        if pin.marker is not None or name == FULL_NAME:
            continue
        previous = pins.get(name)
        if previous is not None:
            if pin.specifier != previous.specifier or pin.url != previous.url:
                raise VerificationError(
                    f"Conflicting unconditional {name} pins: {previous}, {pin}"
                )
            pin.extras.update(previous.extras)
        pins[name] = pin
    return pins


def release_requirements(market: Iterable[str], customer: Iterable[str]) -> list[str]:
    """Retain Market runtime dependencies and apply compatible exact customer pins."""
    pins = _customer_pins(customer)
    dependencies = []
    applied: set[str] = set()
    for raw in market:
        req = Requirement(raw)
        if req.marker and "extra" in str(req.marker):
            continue
        name = canonicalize_name(req.name)
        pin = pins.get(name)
        if pin and not req.marker:
            spec = list(pin.specifier)
            if (
                len(spec) != 1
                or spec[0].operator != "=="
                or pin.marker
                or (
                    name == CORE_NAME
                    and (req.url is not None or spec[0].version.endswith(".*"))
                )
                or not req.specifier.contains(spec[0].version, prereleases=True)
            ):
                raise VerificationError(f"Customer pin conflicts with {req}: {pin}")
            raw = str(pin)
            applied.add(name)
            if req.extras:
                req.specifier = pin.specifier
                req.extras.update(pin.extras)
                raw = str(req)
        dependencies.append(raw)
    dependencies.extend(str(pin) for name, pin in pins.items() if name not in applied)
    return dependencies


def _core_dependencies(wheel: Wheel) -> list[str]:
    return [
        raw
        for raw in _dependencies(wheel)
        if canonicalize_name(Requirement(raw).name) == CORE_NAME
    ]


def _verify_core_dependency(full: Wheel, customer: Wheel, slim: Wheel) -> None:
    matched = release_requirements(
        _core_dependencies(full), _core_dependencies(customer)
    )
    expected = {Requirement(raw) for raw in matched}
    actual = {Requirement(raw) for raw in _core_dependencies(slim)}
    if not any(req.marker is None for req in expected) or actual != expected:
        raise VerificationError(
            "Slim wheel must carry the matched release's unconditional omnibase-core "
            f"dependency: expected {sorted(map(str, expected))}, found {sorted(map(str, actual))}"
        )


def _cli_target_module(target: str, *, name: str, wheel: Wheel) -> str:
    """Return the module for a complete, statically checkable CLI target.

    Trust the release's registered attribute name rather than pinning an
    implementation-specific callable here. The package may expose it through
    a Python re-export, which this archive-only verifier deliberately does not
    import or try to resolve.
    """
    module, separator, attribute = target.partition(":")
    parts = module.split(".") + attribute.split(".")
    if not separator or not all(part.isidentifier() for part in parts):
        raise VerificationError(
            f"{wheel.path} {CLI_GROUP} target for {name!r} must be a complete "
            f"module:callable target; found {target!r}"
        )
    return module


def _require_ep_group_exact(
    slim: Wheel, full: Wheel, group: str, required_names: Iterable[str]
) -> None:
    expected_names = set(required_names)
    full_group = _group(full, group)
    slim_group = _group(slim, group)
    if not expected_names.issubset(full_group):
        missing = sorted(expected_names - full_group.keys())
        raise VerificationError(
            f"Full wheel lacks required {group} entries: {', '.join(missing)}"
        )
    if set(slim_group) != expected_names:
        missing = sorted(expected_names - slim_group.keys())
        extra = sorted(set(slim_group) - expected_names)
        details = []
        if missing:
            details.append(f"missing {', '.join(missing)}")
        if extra:
            details.append(f"unapproved {', '.join(extra)}")
        raise VerificationError(f"Slim wheel {group} entries: {'; '.join(details)}")
    mismatched = [
        name for name in expected_names if slim_group[name] != full_group[name]
    ]
    if mismatched:
        raise VerificationError(
            f"Slim {group} targets differ from full wheel for: "
            f"{', '.join(sorted(mismatched))}"
        )
    if group == CLI_GROUP:
        for name, expected_target in EXPECTED_CLI_TARGETS.items():
            if slim_group.get(name) != expected_target:
                raise VerificationError(
                    f"Slim {group} target for {name!r} must be {expected_target!r}"
                )
        for name, expected_module in EXPECTED_CLI_MODULES.items():
            # The registrations already match byte for byte across both wheels.
            target = slim_group[name]
            module = _cli_target_module(target, name=name, wheel=slim)
            if module != expected_module:
                raise VerificationError(
                    f"Slim {group} module for {name!r} must be {expected_module!r}"
                )
            module_file = module.replace(".", "/") + ".py"
            package_file = module.replace(".", "/") + "/__init__.py"
            if module_file not in slim.members and package_file not in slim.members:
                raise VerificationError(
                    f"Slim {group} target {target!r} has no module file in the wheel"
                )


def verify_wheels(
    full_market_path: str | Path,
    customer_onex_path: str | Path,
    slim_apr_path: str | Path,
) -> dict[str, str | int]:
    """Verify three built wheels and return a compact, printable result."""
    full = read_wheel(full_market_path)
    customer = read_wheel(customer_onex_path)
    slim = read_wheel(slim_apr_path)
    _require_name(full, FULL_NAME)
    _require_name(customer, CUSTOMER_NAME)
    _require_name(slim, SLIM_NAME)

    if slim.version != full.version:
        raise VerificationError(
            f"Slim version {slim.version} must equal full Market version {full.version}"
        )

    require_market_pin(_dependencies(customer), full.version)
    slim_dep_names = {
        canonicalize_name(Requirement(req).name) for req in _dependencies(slim)
    }
    forbidden = slim_dep_names & {
        canonicalize_name(name) for name in FORBIDDEN_SLIM_DEPENDENCIES
    }
    if forbidden:
        raise VerificationError(
            "Slim wheel must not depend on full Market or customer distribution: "
            + ", ".join(sorted(forbidden))
        )

    _verify_core_dependency(full, customer, slim)
    expected_dependencies = {
        Requirement(raw)
        for raw in release_requirements(_dependencies(full), _dependencies(customer))
    }
    actual_dependencies = {Requirement(raw) for raw in _dependencies(slim)}
    if actual_dependencies != expected_dependencies:
        raise VerificationError(
            "Slim dependencies differ from matched Market/customer release"
        )

    slim_namespace = {name for name in slim.members if name.startswith("omnimarket/")}
    full_namespace = {name for name in full.members if name.startswith("omnimarket/")}
    if not slim_namespace:
        raise VerificationError(
            "Slim wheel contains no omnimarket/ source namespace files"
        )
    slim_node_files = {
        name for name in slim_namespace if name.startswith("omnimarket/nodes/")
    }
    unrelated_node_paths = sorted(
        name
        for name in slim_node_files
        if len(name.split("/")) >= 4
        and name.split("/")[2] not in EXPECTED_NODES
        and name not in REQUIRED_RESOLVER_FILES
    )
    if unrelated_node_paths:
        raise VerificationError(
            "Slim wheel contains unrelated node payload: "
            + ", ".join(unrelated_node_paths)
        )

    missing = sorted(slim_namespace - full_namespace)
    if missing:
        raise VerificationError(
            "Slim wheel contains source files absent from full wheel: "
            + ", ".join(missing)
        )

    missing_selected: list[str] = []
    extra_selected: list[str] = []
    for node in EXPECTED_NODES:
        prefix = f"omnimarket/nodes/{node}/"
        full_selected = {name for name in full_namespace if name.startswith(prefix)}
        slim_selected = {name for name in slim_namespace if name.startswith(prefix)}
        missing_selected.extend(sorted(full_selected - slim_selected))
        extra_selected.extend(sorted(slim_selected - full_selected))
    if missing_selected or extra_selected:
        details = []
        if missing_selected:
            details.append("missing " + ", ".join(missing_selected))
        if extra_selected:
            details.append("extra " + ", ".join(extra_selected))
        raise VerificationError(
            "Slim selected-node payload path sets differ from full wheel: "
            + "; ".join(details)
        )

    def is_node_package_file(name: str) -> bool:
        parts = name.split("/")
        return len(parts) >= 4 and parts[0] == "omnimarket" and parts[1] == "nodes"

    full_shared_namespace = {
        name
        for name in full_namespace
        if not is_node_package_file(name) and selected_source_path(name)
    }
    slim_shared_namespace = {
        name for name in slim_namespace if not is_node_package_file(name)
    }
    missing_shared = sorted(full_shared_namespace - slim_shared_namespace)
    extra_shared = sorted(slim_shared_namespace - full_shared_namespace)
    if missing_shared or extra_shared:
        details = []
        if missing_shared:
            details.append("missing " + ", ".join(missing_shared))
        if extra_shared:
            details.append("extra " + ", ".join(extra_shared))
        raise VerificationError(
            "Slim shared source path set differs from full wheel: " + "; ".join(details)
        )

    differing = []
    with (
        zipfile.ZipFile(full.path) as full_archive,
        zipfile.ZipFile(slim.path) as slim_archive,
    ):
        for member in sorted(slim_namespace):
            if slim_archive.read(member) != full_archive.read(member):
                differing.append(member)
    if differing:
        raise VerificationError(
            "Slim source namespace differs from full wheel: " + ", ".join(differing)
        )

    _require_ep_group_exact(slim, full, NODE_GROUP, EXPECTED_NODES)
    _require_ep_group_exact(slim, full, CLI_GROUP, EXPECTED_CLI)
    _require_ep_group_exact(
        slim, full, CLI_HELP_GROUP, EXPECTED_CLI & _group(full, CLI_HELP_GROUP).keys()
    )

    customer_onex = _group(customer, CONSOLE_GROUP).get("onex")
    slim_onex = _group(slim, CONSOLE_GROUP).get("onex")
    if not customer_onex:
        raise VerificationError(
            "Customer wheel does not register console_scripts 'onex'"
        )
    if slim_onex != customer_onex:
        raise VerificationError(
            f"Slim console_scripts 'onex' target {slim_onex!r} must match customer "
            f"target {customer_onex!r}"
        )

    required_metadata = []
    for node in EXPECTED_NODES:
        root = f"omnimarket/nodes/{node}/"
        for filename in ("contract.yaml", "metadata.yaml"):
            candidate = root + filename
            if candidate not in slim.members:
                required_metadata.append(candidate)
    if required_metadata:
        raise VerificationError(
            "Slim wheel is missing required node contracts/metadata: "
            + ", ".join(sorted(required_metadata))
        )
    missing_form_files = sorted(
        (
            REQUIRED_FORM_FILES
            | REQUIRED_SKILL_FILES
            | REQUIRED_MCP_FILES
            | REQUIRED_RESOLVER_FILES
        )
        - slim.members
    )
    if missing_form_files:
        raise VerificationError(
            "Slim wheel is missing required form files: "
            + ", ".join(missing_form_files)
        )

    slim_size = slim.path.stat().st_size
    full_size = full.path.stat().st_size
    if slim_size >= full_size:
        raise VerificationError(
            f"Compressed slim wheel ({slim_size} bytes) is not smaller than full "
            f"wheel ({full_size} bytes)"
        )
    return {
        "full_version": full.version,
        "customer_version": customer.version,
        "slim_version": slim.version,
        "full_size": full_size,
        "slim_size": slim_size,
        "namespace_file_count": len(slim_namespace),
        "node_entry_point_count": len(EXPECTED_NODES),
        "cli_entry_point_count": len(EXPECTED_CLI),
    }


class HandlerCheckAprWheels:
    """Verify the three matched wheels and report their contents."""

    def handle(self, request: ModelCheckRequest) -> ModelCheckResult:
        return ModelCheckResult.model_validate(
            verify_wheels(request.market, request.customer, request.slim)
        )
