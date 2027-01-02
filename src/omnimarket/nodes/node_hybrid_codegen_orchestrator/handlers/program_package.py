# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Render the files of a generated node package that follow from its spec (OMN-28400).

Pure text rendering: no file access, no clock, no random value. The same spec gives the same bytes.

A compute node gets the whole package this repository's checks ask for, and the files that live outside the package
(a test naming the published topic, and the test duration entry). Every other kind keeps the smaller envelope.
"""

from __future__ import annotations

import json

import yaml
from pydantic import BaseModel, ConfigDict

from omnimarket.models.model_codegen_spec import (
    ModelCodegenDeclaredField,
    ModelCodegenSpec,
)
from omnimarket.nodes.node_hybrid_codegen_orchestrator.handlers.program_structure import (
    model_names,
    package_stem,
)

# The line to add under the entry point table of the package file.
ENTRY_POINT_FILE = "pyproject.toml.entry-point"
# Companion files are addressed from the repository root; the writer puts them under this folder of the target.
REPOSITORY_ROOT = "repository"

_SPDX = (
    "# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.\n# SPDX-License-Identifier: MIT\n"
)
# The duration entry of a test nobody has timed yet; the duration record program overwrites it with a measure.
_UNMEASURED = 1.0


class ModelRenderedPackage(BaseModel):
    """The rendered node package and what has to go outside it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    files: dict[str, str]
    repository_files: dict[str, str]


def entry_point_line(spec: ModelCodegenSpec) -> str:
    """The line the node needs under ``[project.entry-points."onex.nodes"]``."""
    name = f"node_{package_stem(spec.node_name)}"
    return f'{name} = "omnimarket.nodes.{name}"'


def _parsed_body(contract_yaml: str) -> dict[str, object]:
    # A lint-passed serialize document is always a mapping; anything else is a direct in-process construction.
    parsed: object = yaml.safe_load(contract_yaml)
    return parsed if isinstance(parsed, dict) else {}


def _declared(fields: dict[str, ModelCodegenDeclaredField]) -> dict[str, object]:
    """The fields as a contract's ``inputs:`` or ``outputs:`` block declares them."""
    rendered: dict[str, object] = {}
    for name, field in fields.items():
        # Not exclude_unset: a spec that crossed the bus has every field set.
        entry = field.model_dump(mode="json", exclude_defaults=True)
        for bound in ("minimum", "maximum"):
            value = entry.get(bound)
            if isinstance(value, float) and value.is_integer():
                entry[bound] = int(value)
        rendered[name] = entry
    return rendered


def _yaml(document: dict[str, object]) -> str:
    return _SPDX + yaml.safe_dump(
        document, default_flow_style=False, sort_keys=False, width=120
    )


def _description(spec: ModelCodegenSpec, package_dir: str) -> str:
    return spec.description or f"{package_dir} node"


def _broker_grants(spec: ModelCodegenSpec) -> list[dict[str, object]]:
    uses = (
        (spec.command_topic, "READ"),
        (spec.command_topic, "DESCRIBE"),
        (spec.terminal_topic, "WRITE"),
        (spec.terminal_topic, "DESCRIBE"),
    )
    return [
        {
            "principal": "${ONEX_ACL_RUNTIME_PRINCIPAL}",
            "grants": [
                {
                    "resource_type": "TOPIC",
                    "pattern": "LITERAL",
                    "name": topic,
                    "operation": operation,
                }
                for topic, operation in uses
            ],
        }
    ]


def _compute_contract(spec: ModelCodegenSpec, contract_yaml: str) -> str:
    stem = package_stem(spec.node_name)
    package_dir = f"node_{stem}"
    base = f"omnimarket.nodes.{package_dir}"
    request, result = model_names(spec)
    body = _parsed_body(contract_yaml)
    # Retry, breaker and timeout numbers: operating limits are not written in a contract.
    body.pop("advanced_features", None)
    body_metadata = body.get("metadata")
    document: dict[str, object] = {
        "name": package_dir,
        "contract_version": {"major": 1, "minor": 0, "patch": 0},
        "node_type": "compute",
        "node_version": {"major": 1, "minor": 0, "patch": 0},
        "description": _description(spec, package_dir),
        "inputs": _declared(spec.inputs),
        "outputs": _declared(spec.outputs),
        "handler_routing": {
            "routing_strategy": "operation_match",
            "handlers": [
                {
                    "operation": spec.handler_method,
                    "handler": {
                        "name": spec.handler_class_name,
                        "module": f"{base}.handlers.handler_{stem}",
                    },
                    "input_model": f"{base}.models.model_{stem}.{request}",
                    "output_model": f"{base}.models.model_{stem}.{result}",
                }
            ],
        },
        "descriptor": {
            "node_archetype": "compute",
            "purity": "pure",
            "idempotent": True,
            "side_effects": [],
            "runtime_profiles": ["main"],
        },
        "event_bus": {
            "subscribe_topics": [spec.command_topic],
            "publish_topics": [spec.terminal_topic],
        },
        "terminal_event": spec.terminal_topic,
        "runtime_dispatch": {
            "command_topic": spec.command_topic,
            "on_demand": {
                "command": f"uv run onex node {package_dir} --input <request.json>",
                "owner": spec.owner,
            },
        },
        "externally_consumed_topics": [spec.terminal_topic],
        "caller_owed": {
            "ticket": spec.caller_ticket,
            "criterion": spec.caller_criterion,
        },
        "broker_acl_grants": _broker_grants(spec),
        "metadata": {
            **(body_metadata if isinstance(body_metadata, dict) else {}),
            "ticket": spec.caller_ticket,
            "transport_type": "kafka",
        },
        "lifecycle": "experimental",
    }
    # What the serialize step added and the program does not declare is kept.
    document.update({k: v for k, v in body.items() if k not in document})
    return _yaml(document)


def _compute_metadata(spec: ModelCodegenSpec) -> str:
    package_dir = f"node_{package_stem(spec.node_name)}"
    stem = package_stem(spec.node_name).removesuffix("_compute")
    words = stem.replace("_", " ").title()
    return _yaml(
        {
            "name": package_dir,
            "version": "0.1.0",
            "description": _description(spec, package_dir),
            "entry_points": {
                "onex.nodes": {package_dir: f"omnimarket.nodes.{package_dir}"}
            },
            "capabilities": {
                "standalone": True,
                "full_runtime": False,
                "requires_network": False,
                "requires_repo": False,
                "requires_secrets": False,
                "requires_docker": False,
                "side_effect_class": "none",
            },
            "dependencies": ["pydantic>=2.0"],
            "license": "MIT",
            "authors": ["OmniNode Team"],
            "tags": ["compute"],
            "display_name": f"{words} Compute",
            "node_role": "compute",
        }
    )


def render_contract(spec: ModelCodegenSpec, contract_yaml: str) -> str:
    """The contract of the generated node, keeping the serialize step's document."""
    if spec.archetype == "compute":
        return _compute_contract(spec, contract_yaml)
    stem = package_stem(spec.node_name)
    package_dir = f"node_{stem}"
    envelope: dict[str, object] = {
        "name": package_dir,
        "contract_version": {"major": 1, "minor": 0, "patch": 0},
        "node_type": spec.archetype,
        "node_version": {"major": 1, "minor": 0, "patch": 0},
        "description": _description(spec, package_dir),
        "handler_routing": {
            "routing_strategy": "operation_match",
            "handlers": [
                {
                    "operation": spec.handler_method,
                    "handler": {
                        "name": spec.handler_class_name,
                        "module": f"omnimarket.nodes.{package_dir}.handlers.handler_{stem}",
                    },
                }
            ],
        },
    }
    header = (
        "# ONEX v2.0 contract -- generated by the hybrid codegen factory\n"
        f"# Node: {spec.node_name}\n"
        "# DO NOT EDIT -- regenerate via node_hybrid_codegen_orchestrator\n"
    )
    merged = {**envelope, **_parsed_body(contract_yaml)}
    return header + yaml.safe_dump(merged, default_flow_style=False, sort_keys=False)


def _formatted_handler(spec: ModelCodegenSpec, source_text: str) -> str:
    """The program's long lines, one name per line with a trailing comma: a form the formatter keeps at any length."""
    stem = package_stem(spec.node_name)
    request, result = model_names(spec)
    method = spec.handler_method
    wrapped = (
        (
            f"from ..models.model_{stem} import {request}, {result}\n",
            f"from ..models.model_{stem} import (\n    {request},\n    {result},\n)\n",
        ),
        (
            f"    def {method}(self, request: {request}) -> {result}:\n",
            f"    def {method}(\n        self,\n        request: {request},\n    ) -> {result}:\n",
        ),
        (
            f"def decide(request: {request}) -> {result}:\n",
            f"def decide(\n    request: {request},\n) -> {result}:\n",
        ),
    )
    for line, broken in wrapped:
        source_text = source_text.replace(line, broken, 1)
    return source_text


def _topic_test(spec: ModelCodegenSpec) -> str:
    stem = package_stem(spec.node_name)
    outputs = "".join(f'        "{name}",\n' for name in spec.outputs)
    return (
        f"{_SPDX}"
        f'"""The contract of node_{stem} names its published topic and outputs."""\n'
        "\n"
        "from __future__ import annotations\n"
        "\n"
        "from pathlib import Path\n"
        "\n"
        "import yaml\n"
        "\n"
        f"from omnimarket.nodes.node_{stem}.handlers import (\n"
        f"    handler_{stem} as handler_module,\n"
        ")\n"
        "\n"
        "_TOPICS = [\n"
        f'    "{spec.terminal_topic}",\n'
        "]\n"
        "\n"
        "\n"
        "def test_contract_names_the_published_topic() -> None:\n"
        "    path = Path(handler_module.__file__).parents[1]\n"
        '    text = (path / "contract.yaml").read_text(encoding="utf-8")\n'
        "    contract = yaml.safe_load(text)\n"
        '    assert contract["event_bus"]["publish_topics"] == _TOPICS\n'
        '    assert contract["terminal_event"] == _TOPICS[0]\n'
        '    assert list(contract["outputs"]) == [\n'
        f"{outputs}"
        "    ]\n"
    )


def _handlers_init(spec: ModelCodegenSpec) -> str:
    stem = package_stem(spec.node_name)
    name = spec.handler_class_name
    header = _SPDX if spec.archetype == "compute" else ""
    return (
        f"{header}"
        f'"""Handlers for the generated {spec.node_name} node."""\n'
        "\n"
        f"from omnimarket.nodes.node_{stem}.handlers.handler_{stem} import (\n"
        f"    {name},\n"
        ")\n"
        "\n"
        f'__all__ = ["{name}"]\n'
    )


def render_package(
    spec: ModelCodegenSpec,
    contract_yaml: str,
    source_text: str,
    models_source: str,
) -> ModelRenderedPackage:
    """Every file of the node package, keyed by path relative to the package."""
    stem = package_stem(spec.node_name)
    package_dir = f"node_{stem}"
    compute = spec.archetype == "compute"
    contract = render_contract(spec, contract_yaml)
    if compute:
        init = f'{_SPDX}"""{package_dir}."""\n'
        metadata = _compute_metadata(spec)
        handler = (
            f"{_SPDX}"
            f'"""Handler of {package_dir}."""\n'
            "\n"
            f"{_formatted_handler(spec, source_text)}"
        )
        models_init = f'{_SPDX}"""Models."""\n'
        models = f'{_SPDX}"""Models of {package_dir}."""\n\n{models_source}'
        tests_init = _SPDX
        # The acceptance control imports the node top-level; in the repository it has its full path.
        test = _SPDX + spec.handler_test_source.replace(
            f"from node_{stem}.", f"from omnimarket.nodes.node_{stem}."
        )
    else:
        init = ""
        metadata = (
            f"name: {package_dir}\n"
            'version: "1.0.0"\n'
            f'description: "{spec.description or f"{spec.node_name} node"}"\n'
            f'node_role: "{spec.archetype}"\n'
        )
        handler = source_text
        models_init = ""
        models = models_source
        tests_init = ""
        test = spec.handler_test_source
    files = {
        "__init__.py": init,
        "contract.yaml": contract,
        "metadata.yaml": metadata,
        "handlers/__init__.py": _handlers_init(spec),
        f"handlers/handler_{stem}.py": handler,
        "models/__init__.py": models_init,
        f"models/model_{stem}.py": models,
        # OMN-21153: one test per generated handler ships in the package.
        "tests/__init__.py": tests_init,
        f"tests/test_handler_{stem}.py": test,
    }
    if not compute:
        return ModelRenderedPackage(files=files, repository_files={})
    test_path = f"tests/nodes/{package_dir}/test_{stem}.py"
    record = test_path.replace("/", "__").removesuffix(".py")
    return ModelRenderedPackage(
        files=files,
        repository_files={
            f"tests/nodes/{package_dir}/__init__.py": _SPDX,
            test_path: _topic_test(spec),
            f"config/test_file_durations.d/{record}.json": (
                json.dumps({test_path: _UNMEASURED}, indent=2) + "\n"
            ),
            ENTRY_POINT_FILE: f"{entry_point_line(spec)}\n",
        },
    )


__all__ = [
    "ENTRY_POINT_FILE",
    "REPOSITORY_ROOT",
    "ModelRenderedPackage",
    "entry_point_line",
    "render_contract",
    "render_package",
]
