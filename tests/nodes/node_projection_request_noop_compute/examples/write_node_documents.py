# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Write a node's contract.yaml and metadata.yaml from one request file and its frame.

``write_node_documents.py <request.json> <frame_output.json> [--apply ROOT | --check ROOT]``

The node package, the handler and its input and output models are read from the
frame. Every other value stands in the request; this program decides none. Without
a flag the files are printed as JSON; the same inputs give the same bytes.

``node_contract_serialize_compute`` is not the first step: its document holds a
``metadata`` block and ``advanced_features`` and none of the handler or input and
output model keys the runtime reads, so nothing of it would survive.
"""

from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

import yaml
from move_to_shared import emit, read_request
from pydantic import BaseModel, ConfigDict, Field


class _Strict(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", populate_by_name=True)


class Version(_Strict):
    major: int
    minor: int
    patch: int


class Descriptor(_Strict):
    node_archetype: str
    purity: str
    idempotent: bool
    runtime_profiles: list[str]


class OnDemand(_Strict):
    command: str
    owner: str


class RuntimeDispatch(_Strict):
    """A local node says why no topic reaches it; a bus node names its command topic."""

    addressable: bool | None = None
    invocation_mode: str | None = None
    reason: str | None = None
    external_trigger: str | None = None
    command_topic: str | None = None
    on_demand: OnDemand


class EventBus(_Strict):
    subscribe_topics: list[str]
    publish_topics: list[str]


class Replay(_Strict):
    deterministic: bool


class CallerOwed(_Strict):
    ticket: str
    criterion: str


class Grant(_Strict):
    resource_type: str
    pattern: str
    name: str
    operation: str


class PrincipalGrants(_Strict):
    principal: str
    grants: list[Grant]


class ContractMetadata(_Strict):
    description: str
    author: str
    license: str
    created: str
    transport_type: str
    tags: list[str]


class Contract(_Strict):
    lifecycle: str
    node_type: str
    contract_version: Version
    node_version: Version
    description: str
    input_description: str
    output_description: str
    routing_strategy: str
    operation: str
    descriptor: Descriptor
    runtime_dispatch: RuntimeDispatch
    event_bus: EventBus
    terminal_event: str | None = None
    externally_consumed_topics: list[str] | None = None
    caller_owed: CallerOwed | None = None
    broker_acl_grants: list[PrincipalGrants] | None = None
    replay: Replay
    metadata: ContractMetadata


class Capabilities(_Strict):
    standalone: bool
    full_runtime: bool
    requires_network: bool
    requires_repo: bool
    requires_secrets: bool
    requires_docker: bool
    side_effect_class: str


class Metadata(_Strict):
    version: str
    description: str
    omnibase_core_compat: str
    capabilities: Capabilities
    dependencies: list[str]
    authors: list[str]
    license: str
    tags: list[str]
    pack: str
    display_name: str
    node_role: str


class Request(_Strict):
    frame_root: str
    header: list[str]
    contract: Contract
    metadata: Metadata


class FrameFacts(_Strict):
    package: str
    handler_module: str
    handler_class: str
    input_name: str
    input_module: str
    output_name: str
    output_module: str


def read_frame(frame: dict[str, object], frame_root: str) -> FrameFacts:
    entries = frame["files"]
    assert isinstance(entries, list)
    files = {entry["path"]: entry["content"] for entry in entries}
    handlers = [
        path
        for path in files
        if path.startswith(f"{frame_root}/") and "/handlers/handler_" in path
    ]
    if len(handlers) != 1:
        raise SystemExit(
            f"refused: the frame holds {len(handlers)} handler files, not one"
        )
    tree = ast.parse(files[handlers[0]])
    origins = {
        alias.name: str(node.module)
        for node in tree.body
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
    }
    handler_class, method = next(
        (node, item)
        for node in tree.body
        if isinstance(node, ast.ClassDef)
        for item in node.body
        if isinstance(item, ast.FunctionDef) and item.name == "handle"
    )
    input_annotation = method.args.args[1].annotation
    assert input_annotation is not None
    assert method.returns is not None
    input_name = ast.unparse(input_annotation)
    output_name = ast.unparse(method.returns)
    return FrameFacts(
        package=handlers[0].removeprefix(f"{frame_root}/").split("/")[0],
        handler_module=handlers[0]
        .removeprefix("src/")
        .removesuffix(".py")
        .replace("/", "."),
        handler_class=handler_class.name,
        input_name=input_name,
        input_module=origins[input_name],
        output_name=output_name,
        output_module=origins[output_name],
    )


class ModelRef(_Strict):
    name: str
    module: str
    description: str


class HandlerBlock(_Strict):
    module: str
    class_name: str = Field(serialization_alias="class")
    input_model: str
    output_model: str


class HandlerRef(_Strict):
    name: str
    module: str


class Route(_Strict):
    operation: str
    handler: HandlerRef
    input_model: str
    output_model: str


class Routing(_Strict):
    routing_strategy: str
    default_handler: str
    handlers: list[Route]


class ContractDocument(_Strict):
    """The runtime's form; the field order is the order written."""

    name: str
    contract_name: str
    node_name: str
    lifecycle: str
    node_type: str
    contract_version: Version
    node_version: Version
    description: str
    input_model: ModelRef
    output_model: ModelRef
    handler: HandlerBlock
    handler_routing: Routing
    descriptor: Descriptor
    runtime_dispatch: RuntimeDispatch
    event_bus: EventBus
    terminal_event: str | None
    externally_consumed_topics: list[str] | None
    caller_owed: CallerOwed | None
    broker_acl_grants: list[PrincipalGrants] | None
    replay: Replay
    metadata: ContractMetadata


def contract_document(value: Contract, facts: FrameFacts) -> dict[str, object]:
    input_path = f"{facts.input_module}.{facts.input_name}"
    output_path = f"{facts.output_module}.{facts.output_name}"
    route = Route(
        operation=value.operation,
        handler=HandlerRef(name=facts.handler_class, module=facts.handler_module),
        input_model=input_path,
        output_model=output_path,
    )
    document = ContractDocument(
        name=facts.package,
        contract_name=facts.package,
        node_name=facts.package,
        lifecycle=value.lifecycle,
        node_type=value.node_type,
        contract_version=value.contract_version,
        node_version=value.node_version,
        description=value.description,
        input_model=ModelRef(
            name=facts.input_name,
            module=facts.input_module,
            description=value.input_description,
        ),
        output_model=ModelRef(
            name=facts.output_name,
            module=facts.output_module,
            description=value.output_description,
        ),
        handler=HandlerBlock(
            module=facts.handler_module,
            class_name=facts.handler_class,
            input_model=input_path,
            output_model=output_path,
        ),
        handler_routing=Routing(
            routing_strategy=value.routing_strategy,
            default_handler=f"{facts.handler_module}:{facts.handler_class}",
            handlers=[route],
        ),
        descriptor=value.descriptor,
        runtime_dispatch=value.runtime_dispatch,
        event_bus=value.event_bus,
        terminal_event=value.terminal_event,
        externally_consumed_topics=value.externally_consumed_topics,
        caller_owed=value.caller_owed,
        broker_acl_grants=value.broker_acl_grants,
        replay=value.replay,
        metadata=value.metadata,
    )
    return document.model_dump(by_alias=True, exclude_none=True)


def metadata_document(
    value: Metadata, facts: FrameFacts, frame_root: str
) -> dict[str, object]:
    module = f"{frame_root.removeprefix('src/').replace('/', '.')}.{facts.package}"
    body = value.model_dump()
    head = {
        key: body.pop(key) for key in ("version", "description", "omnibase_core_compat")
    }
    return {
        "name": facts.package,
        **head,
        "entry_points": {"onex.nodes": {facts.package: module}},
        **body,
    }


class _IndentedLists(yaml.SafeDumper):
    """List items indented under their key, as the repository's formatter writes."""

    def increase_indent(self, flow: bool = False, indentless: bool = False) -> None:
        super().increase_indent(flow, False)


def yaml_text(header: list[str], document: dict[str, object]) -> str:
    comment = "".join(f"# {line}".rstrip() + "\n" for line in header)
    body = yaml.dump(
        document, Dumper=_IndentedLists, sort_keys=False, width=sys.maxsize
    )
    return comment + body


def build(request: Request, frame: dict[str, object]) -> dict[str, str]:
    facts = read_frame(frame, request.frame_root)
    package = f"{request.frame_root}/{facts.package}"
    return {
        f"{package}/contract.yaml": yaml_text(
            request.header, contract_document(request.contract, facts)
        ),
        f"{package}/metadata.yaml": yaml_text(
            request.header,
            metadata_document(request.metadata, facts, request.frame_root),
        ),
    }


def main(argv: list[str]) -> int:
    request = read_request(Request, argv[0])
    frame = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    return emit(build(request, frame), argv[2:])


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
