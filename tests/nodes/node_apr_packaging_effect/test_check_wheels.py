# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Deterministic offline checks for check_wheels.py."""

from __future__ import annotations

import tempfile
import unittest
import zipfile
from pathlib import Path

import pytest

from omnimarket.nodes.node_apr_packaging_effect.handlers.handler_check_wheels import (
    EXPECTED_NODES,
    SELECTED_SHARED_FILES,
    VerificationError,
    verify_wheels,
)

MARKET_VERSION = "0.4.327"
ONEX_VERSION = "0.0.1.post1"
CORE_REQUIREMENT = "omnibase-core>=0.47.75,<0.48.0"
CORE_VERSION = "0.47.76"
CORE_PIN = f"omnibase-core=={CORE_VERSION}"
ONEX_TARGET = "omnibase_core.cli.cli_commands:cli"
NODE_TARGETS = {name: f"omnimarket.nodes.{name}" for name in EXPECTED_NODES}
CLI_TARGETS = {
    "performance-review": (
        "omnimarket.nodes.node_agent_performance_review_form_effect.cli:"
        "performance_review_group"
    ),
    "mcp-server": "omnimarket.nodes.node_mcp_server_effect.runtime_local_mcp:mcp_server_group",
}


def _ep_text(groups: dict[str, dict[str, str]]) -> bytes:
    lines = []
    for group, entries in sorted(groups.items()):
        lines.append(f"[{group}]")
        lines.extend(f"{name} = {target}" for name, target in sorted(entries.items()))
        lines.append("")
    return "\n".join(lines).encode()


def _write_wheel(
    path: Path,
    *,
    name: str,
    version: str,
    dependencies: tuple[str, ...] = (),
    groups: dict[str, dict[str, str]] | None = None,
    files: dict[str, bytes] | None = None,
) -> Path:
    normalized = name.replace("-", "_")
    dist_info = f"{normalized}-{version}.dist-info"
    metadata = [
        "Metadata-Version: 2.3",
        f"Name: {name}",
        f"Version: {version}",
    ]
    metadata.extend(f"Requires-Dist: {dep}" for dep in dependencies)
    payload = dict(files or {})
    payload[f"{dist_info}/METADATA"] = ("\n".join(metadata) + "\n").encode()
    payload[f"{dist_info}/WHEEL"] = (
        b"Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
    )
    if groups:
        payload[f"{dist_info}/entry_points.txt"] = _ep_text(groups)
    with zipfile.ZipFile(
        path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9
    ) as archive:
        for member, data in sorted(payload.items()):
            archive.writestr(member, data)
    return path


def _feature_files() -> dict[str, bytes]:
    files = {}
    for node in EXPECTED_NODES:
        root = f"omnimarket/nodes/{node}/"
        files[root + "contract.yaml"] = f"name: {node}\n".encode()
        files[root + "metadata.yaml"] = f"node: {node}\n".encode()
        files[root + "__init__.py"] = f'"""{node}."""\n'.encode()
        files[root + "handler.py"] = f"NODE = {node!r}\n".encode()
    form = "omnimarket/nodes/node_agent_performance_review_form_effect/"
    files[form + "cli.py"] = b"def performance_review_group(): pass\n"
    files[form + "page/index.html"] = b"<html>APR form</html>"
    files[form + "page/styles.css"] = b"body { color: #111; }\n"
    files["omnimarket/nodes/node_mcp_server_effect/runtime_local_mcp.py"] = (
        b"def mcp_server_group(): pass\n"
    )
    files["omnimarket/nodes/node_mcp_server_effect/local_profiles.yaml"] = (
        b"profiles: {}\n"
    )
    files["omnimarket/models/agent_performance_review/secret_patterns.yaml"] = (
        b"patterns: []\n"
    )
    files["omnimarket/adapters/codex/skills/agent-performance-review/SKILL.md"] = (
        b"codex"
    )
    files["omnimarket/adapters/claude_code/agent-performance-review_SKILL.md"] = (
        b"claude"
    )
    for path in SELECTED_SHARED_FILES:
        files.setdefault(path, b"# required shared fixture\n")
    return files


class VerifyWheelsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.full_path = self.root / "omnimarket.whl"
        self.customer_path = self.root / "omninode_onex.whl"
        self.slim_path = self.root / "omninode_apr.whl"
        feature = _feature_files()
        shared = {
            "omnimarket/models/agent_performance_review/shared_helper.py": b"shared module retained by the light build\n",
            "omnimarket/models/agent_performance_review/shared_rules.yaml": b"rules: [shared]\n",
        }
        excluded_node = {
            "omnimarket/nodes/node_full_market_only/__init__.py": b"\n",
            "omnimarket/nodes/node_full_market_only/runtime.py": b"full-only node\n",
        }
        self.full_files = {
            **feature,
            **shared,
            **excluded_node,
        }
        self.slim_files = {**feature, **shared}
        self._build()

    def tearDown(self) -> None:
        self.temp.cleanup()

    def _build(
        self,
        *,
        full_dependencies: tuple[str, ...] = (CORE_REQUIREMENT,),
        customer_core: tuple[str, ...] = (CORE_PIN,),
        slim_dependencies: tuple[str, ...] = (CORE_PIN,),
        cli_targets: dict[str, str] | None = None,
        slim_groups: dict[str, dict[str, str]] | None = None,
        full_help: dict[str, str] | None = None,
    ) -> None:
        commands = CLI_TARGETS if cli_targets is None else cli_targets
        _write_wheel(
            self.full_path,
            name="omnimarket",
            version=MARKET_VERSION,
            dependencies=full_dependencies,
            groups={
                "onex.nodes": NODE_TARGETS,
                "onex.cli": commands,
                **({"onex.cli.help": full_help} if full_help is not None else {}),
            },
            files=self.full_files,
        )
        _write_wheel(
            self.customer_path,
            name="omninode-onex",
            version=ONEX_VERSION,
            dependencies=(f"omnimarket=={MARKET_VERSION}", *customer_core),
            groups={"console_scripts": {"onex": ONEX_TARGET}},
        )
        _write_wheel(
            self.slim_path,
            name="omninode-apr",
            version=MARKET_VERSION,
            dependencies=slim_dependencies,
            groups={
                "onex.nodes": NODE_TARGETS,
                "onex.cli": commands,
                "console_scripts": {"onex": ONEX_TARGET},
                **(slim_groups or {}),
            },
            files=self.slim_files,
        )

    def test_accepts_same_version_source_subset_and_entry_points(self) -> None:
        result = verify_wheels(self.full_path, self.customer_path, self.slim_path)
        assert result["full_version"] == MARKET_VERSION
        assert result["slim_version"] == MARKET_VERSION
        assert result["node_entry_point_count"] == 5
        assert result["cli_entry_point_count"] == 2
        assert result["slim_size"] < result["full_size"]

    def test_help_metadata_must_match_selected_full_entries(self) -> None:
        full_help = {
            "mcp-server": "Serve local MCP.",
            "performance-review": "Manage reviews.",
            "unrelated": "Other command.",
        }
        selected = {
            name: full_help[name] for name in ("mcp-server", "performance-review")
        }
        self._build(full_help=full_help, slim_groups={"onex.cli.help": selected})
        verify_wheels(self.full_path, self.customer_path, self.slim_path)
        for invalid in (
            {},
            {"mcp-server": "Wrong.", "performance-review": "Manage reviews."},
            {**selected, "unrelated": "Other command."},
        ):
            self._build(full_help=full_help, slim_groups={"onex.cli.help": invalid})
            with pytest.raises(VerificationError, match=r"onex\.cli\.help"):
                verify_wheels(self.full_path, self.customer_path, self.slim_path)

    def test_partial_help_metadata_remains_supported(self) -> None:
        help_entries = {"mcp-server": "Serve local MCP."}
        self._build(full_help=help_entries, slim_groups={"onex.cli.help": help_entries})
        verify_wheels(self.full_path, self.customer_path, self.slim_path)

    def test_requires_slim_core_dependency_from_the_release(self) -> None:
        for dependencies in (
            (),
            ("omnibase-core==0.47.75",),
            ("omnibase-core>=0.47.75",),
            (f"{CORE_PIN}; extra == 'cli'",),
            (f"{CORE_PIN}; sys_platform == 'darwin'",),
            (CORE_PIN, "omnibase-core<0.47.76"),
        ):
            with self.subTest(dependencies=dependencies):
                self._build(slim_dependencies=dependencies)
                with pytest.raises(VerificationError, match="omnibase-core"):
                    verify_wheels(self.full_path, self.customer_path, self.slim_path)

    def test_requires_market_to_declare_core_for_the_base_install(self) -> None:
        self._build(
            full_dependencies=(f"{CORE_REQUIREMENT}; extra == 'cli'",),
            slim_dependencies=(),
        )
        with pytest.raises(VerificationError, match="omnibase-core"):
            verify_wheels(self.full_path, self.customer_path, self.slim_path)

    def test_uses_unconditional_customer_core_pin_in_either_order(self) -> None:
        optional = "omnibase-core==0.47.79; extra == 'test'"
        for customer in ((CORE_PIN, optional), (optional, CORE_PIN)):
            with self.subTest(customer=customer):
                self._build(customer_core=customer)
                verify_wheels(self.full_path, self.customer_path, self.slim_path)
        self._build(customer_core=(optional,), slim_dependencies=(CORE_REQUIREMENT,))
        verify_wheels(self.full_path, self.customer_path, self.slim_path)

    def test_rejects_conflicting_unconditional_customer_core_pins_in_either_order(
        self,
    ) -> None:
        other = "omnibase-core==0.47.79"
        for customer in ((CORE_PIN, other), (other, CORE_PIN)):
            with self.subTest(customer=customer):
                self._build(customer_core=customer, slim_dependencies=(customer[-1],))
                with pytest.raises(VerificationError, match="omnibase-core"):
                    verify_wheels(self.full_path, self.customer_path, self.slim_path)

    def test_pins_core_without_dropping_market_extras(self) -> None:
        market = "omnibase-core[cli]>=0.47.75,<0.48.0"
        self._build(
            full_dependencies=(market,),
            slim_dependencies=(f"omnibase-core[cli]=={CORE_VERSION}",),
        )
        verify_wheels(self.full_path, self.customer_path, self.slim_path)
        for incomplete in (market, CORE_PIN):
            with self.subTest(slim=incomplete):
                self._build(
                    full_dependencies=(market,), slim_dependencies=(incomplete,)
                )
                with pytest.raises(VerificationError, match="omnibase-core"):
                    verify_wheels(self.full_path, self.customer_path, self.slim_path)

    def test_rejects_customer_core_pin_incompatible_with_market(self) -> None:
        self._build(full_dependencies=("omnibase-core>=0.48.0",))
        with pytest.raises(VerificationError, match="omnibase-core"):
            verify_wheels(self.full_path, self.customer_path, self.slim_path)

    def test_retains_market_core_requirement_if_customer_does_not_pin_it(self) -> None:
        self._build(
            customer_core=(), slim_dependencies=("Omnibase_Core<0.48.0,>=0.47.75",)
        )
        verify_wheels(self.full_path, self.customer_path, self.slim_path)
        self._build(customer_core=(), slim_dependencies=("omnibase-core>=0.49",))
        with pytest.raises(VerificationError, match="omnibase-core"):
            verify_wheels(self.full_path, self.customer_path, self.slim_path)

    def test_rejects_wrong_case_in_slim_entry_point_names(self) -> None:
        for group, entries, required_name in (
            ("console_scripts", {"onex": ONEX_TARGET}, "onex"),
            ("onex.cli", CLI_TARGETS, "performance-review"),
            ("onex.nodes", NODE_TARGETS, "node_mcp_server_effect"),
        ):
            with self.subTest(group=group):
                renamed = entries.copy()
                renamed[required_name.upper()] = renamed.pop(required_name)
                self._build(slim_groups={group: renamed})
                with pytest.raises(VerificationError, match=required_name):
                    verify_wheels(self.full_path, self.customer_path, self.slim_path)

    def test_allows_distinct_case_sensitive_names_in_full_market(self) -> None:
        self._build(
            cli_targets={
                **CLI_TARGETS,
                "PERFORMANCE-REVIEW": CLI_TARGETS["performance-review"],
            },
            slim_groups={"onex.cli": CLI_TARGETS},
        )
        verify_wheels(self.full_path, self.customer_path, self.slim_path)

    def test_rejects_customer_pin_mismatch(self) -> None:
        _write_wheel(
            self.customer_path,
            name="omninode-onex",
            version=ONEX_VERSION,
            dependencies=("omnimarket==0.4.326",),
            groups={"console_scripts": {"onex": ONEX_TARGET}},
        )
        with pytest.raises(VerificationError, match=r"exact omnimarket==0\.4\.327"):
            verify_wheels(self.full_path, self.customer_path, self.slim_path)

    def test_rejects_slim_market_or_customer_dependency(self) -> None:
        self._build(slim_dependencies=("omnimarket>=0.4.0",))
        with pytest.raises(VerificationError, match="must not depend"):
            verify_wheels(self.full_path, self.customer_path, self.slim_path)

    def test_rejects_missing_non_core_dependency(self) -> None:
        self._build(full_dependencies=(CORE_REQUIREMENT, "httpx>=0.27"))
        with pytest.raises(VerificationError, match="dependencies differ"):
            verify_wheels(self.full_path, self.customer_path, self.slim_path)

    def test_rejects_missing_host_skill_even_if_both_wheels_lack_it(self) -> None:
        skill = "omnimarket/adapters/claude_code/agent-performance-review_SKILL.md"
        del self.full_files[skill]
        del self.slim_files[skill]
        self._build()
        with pytest.raises(VerificationError, match="required form files"):
            verify_wheels(self.full_path, self.customer_path, self.slim_path)

    def test_rejects_source_drift(self) -> None:
        self.slim_files[
            "omnimarket/nodes/node_agent_performance_review_form_effect/contract.yaml"
        ] = b"changed\n"
        self._build()
        with pytest.raises(VerificationError, match="source namespace differs"):
            verify_wheels(self.full_path, self.customer_path, self.slim_path)

    def test_rejects_missing_shared_source_file(self) -> None:
        del self.slim_files[
            "omnimarket/models/agent_performance_review/shared_helper.py"
        ]
        self._build()
        with pytest.raises(
            VerificationError, match=r"shared source path set differs.*missing"
        ):
            verify_wheels(self.full_path, self.customer_path, self.slim_path)

    def test_rejects_missing_selected_node_payload(self) -> None:
        del self.slim_files[
            "omnimarket/nodes/node_agent_performance_review_store_effect/handler.py"
        ]
        self._build()
        with pytest.raises(
            VerificationError, match=r"payload path sets differ.*missing"
        ):
            verify_wheels(self.full_path, self.customer_path, self.slim_path)

    def test_rejects_extra_unrelated_node_payload(self) -> None:
        self.slim_files["omnimarket/nodes/node_unrelated/__init__.py"] = b"\n"
        self._build()
        with pytest.raises(VerificationError, match="unrelated node payload"):
            verify_wheels(self.full_path, self.customer_path, self.slim_path)

    def test_requires_resolver_contract_and_excludes_other_node_members(self) -> None:
        root = "omnimarket/nodes/node_overlay_roots_resolve_effect/"
        contract = root + "contract.yaml"
        del self.slim_files[contract]
        self._build()
        with pytest.raises(VerificationError, match="required form files"):
            verify_wheels(self.full_path, self.customer_path, self.slim_path)
        self.slim_files[contract] = self.full_files[contract]
        self.slim_files[root + "unrelated.py"] = b"unrelated"
        self._build()
        with pytest.raises(VerificationError, match="unrelated node payload"):
            verify_wheels(self.full_path, self.customer_path, self.slim_path)

    def test_rejects_unrelated_node_entry_point(self) -> None:
        _write_wheel(
            self.slim_path,
            name="omninode-apr",
            version=MARKET_VERSION,
            dependencies=(CORE_PIN,),
            groups={
                "onex.nodes": {
                    **NODE_TARGETS,
                    "node_unrelated": "omnimarket.nodes.unrelated",
                },
                "onex.cli": CLI_TARGETS,
                "console_scripts": {"onex": ONEX_TARGET},
            },
            files=self.slim_files,
        )
        with pytest.raises(VerificationError, match="unapproved node_unrelated"):
            verify_wheels(self.full_path, self.customer_path, self.slim_path)

    def test_rejects_missing_feature_resource(self) -> None:
        del self.slim_files[
            "omnimarket/nodes/node_agent_performance_review_form_effect/metadata.yaml"
        ]
        self._build()
        with pytest.raises(
            VerificationError, match=r"payload path sets differ.*missing"
        ):
            verify_wheels(self.full_path, self.customer_path, self.slim_path)

    def test_rejects_missing_form_page_or_overlay_asset(self) -> None:
        del self.slim_files[
            "omnimarket/nodes/node_agent_performance_review_form_effect/page/index.html"
        ]
        self.full_files.pop(
            "omnimarket/nodes/node_agent_performance_review_form_effect/page/index.html"
        )
        self._build()
        with pytest.raises(VerificationError, match="required form files"):
            verify_wheels(self.full_path, self.customer_path, self.slim_path)

    def test_rejects_missing_actual_cli_module(self) -> None:
        del self.slim_files[
            "omnimarket/nodes/node_agent_performance_review_form_effect/cli.py"
        ]
        self.full_files.pop(
            "omnimarket/nodes/node_agent_performance_review_form_effect/cli.py"
        )
        self._build()
        with pytest.raises(VerificationError, match="has no module file"):
            verify_wheels(self.full_path, self.customer_path, self.slim_path)

    def test_rejects_missing_or_malformed_mcp_cli_callable(self) -> None:
        malformed_targets = (
            "omnimarket.nodes.node_agent_performance_review_form_effect.cli",
            "omnimarket.nodes.node_agent_performance_review_form_effect.cli:",
            "omnimarket.nodes.node_agent_performance_review_form_effect.cli:bad-name",
            "omnimarket.nodes.node_agent_performance_review_form_effect.cli:serve:extra",
        )
        for target in malformed_targets:
            with self.subTest(target=target):
                self._build(cli_targets={**CLI_TARGETS, "performance-review": target})
                with pytest.raises(
                    VerificationError, match="target for 'performance-review'"
                ):
                    verify_wheels(self.full_path, self.customer_path, self.slim_path)

    def test_rejects_onex_launcher_mismatch(self) -> None:
        _write_wheel(
            self.slim_path,
            name="omninode-apr",
            version=MARKET_VERSION,
            dependencies=(CORE_PIN,),
            groups={
                "onex.nodes": NODE_TARGETS,
                "onex.cli": CLI_TARGETS,
                "console_scripts": {"onex": "omnimarket.cli:cli"},
            },
            files=self.slim_files,
        )
        with pytest.raises(VerificationError, match="must match customer target"):
            verify_wheels(self.full_path, self.customer_path, self.slim_path)


if __name__ == "__main__":
    unittest.main()
