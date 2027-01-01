# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerNodeFrameSwiftProtocol: write a contract as a Swift protocol with its descriptor (OMN-28867).

COMPUTE, in process: ``handle(ModelNodeFrameSwiftProtocolRequest) -> ModelNodeFrameSwiftProtocolResult``, declared in
the contract under ``in_process_handlers``. The models are written and read by ``FRAME_SWIFT``; nothing of contract or
models is imported or run. The same request gives the same bytes. A contract with more than one operation, one command
topic and one end is refused by name.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from typing import Final, Literal

import yaml
from pydantic import ValidationError

from omnimarket.nodes.node_node_frame_compute.container.container_frame_swift import (
    FRAME_SWIFT,
    swift_literal,
)
from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_compute import (
    ModelFrameEnum,
    ModelFrameRecord,
    ModelFrameRefusal,
)
from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_swift import (
    ModelNodeFrameSwiftRequest,
    ModelSwiftUnion,
)
from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_swift_protocol import (
    ModelNodeFrameSwiftProtocolRequest,
    ModelNodeFrameSwiftProtocolResult,
    ModelSwiftContract,
)

_HEAD: Final = (
    "// SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.\n"
    "// SPDX-License-Identifier: MIT\n"
    "// Written from the contract. Do not edit.\n"
)
_CONTRACT_NAME: Final = re.compile(r"[a-z][a-z0-9]*(_[a-z0-9]+)*")
_NOT_A_MAPPING: Final = "the contract is not one mapping of names"
_NOT_JSON: Final = "the contract holds a value JSON does not have"
_NAME_FORM: Final = "a contract name Swift cannot carry"
_KIND: Final = "only an effect node has a Swift form"
_ONE_OPERATION: Final = "exactly one operation"
_ONE_COMMAND: Final = "exactly one command topic"
_ONE_END: Final = "exactly one published topic, the terminal event"
_NOT_A_RECORD: Final = "a model that is not a record of the given module"
_TAKEN: Final = "a name the written protocol needs itself"


def swift_stem(name: str, major: int) -> str | None:
    """
    The beginning of every Swift name of a contract, or None when _CONTRACT_NAME does not match the whole `name`.
    The parts of `name` between the underscores, each with its first character in upper case and the rest as it is,
    joined; then "V" and `major`. "send_question_effect" with 1 gives "SendQuestionEffectV1".
    """
    if _CONTRACT_NAME.fullmatch(name) is None:
        return None
    return (
        "".join(part[:1].upper() + part[1:] for part in name.split("_")) + f"V{major}"
    )


def contract_refusal(
    contract: ModelSwiftContract, module: str, records: tuple[str, ...]
) -> ModelFrameRefusal | None:
    """
    The first reason why a contract has no Swift form, or None. Each is ModelFrameRefusal(method=..., parameter=...,
    reason=...), in this order:
    1. contract.node_type is not "effect": "", "node_type", _KIND.
    2. not exactly one entry in contract.handler_routing.handlers: "", "handler_routing", _ONE_OPERATION.
    3. not exactly one topic in contract.event_bus.subscribe_topics: "", "subscribe_topics", _ONE_COMMAND.
    4. contract.event_bus.publish_topics is not exactly the one topic contract.terminal_event: "", "publish_topics",
       _ONE_END.
    5. input_model of the one operation is not `module`, a dot and a name of `records`: the operation's name,
       "input_model", _NOT_A_RECORD.
    6. output_model in the same way: the operation's name, "output_model", _NOT_A_RECORD.
    """
    if contract.node_type != "effect":
        return ModelFrameRefusal(parameter="node_type", reason=_KIND)
    handlers = contract.handler_routing.handlers
    if len(handlers) != 1:
        return ModelFrameRefusal(parameter="handler_routing", reason=_ONE_OPERATION)
    if len(contract.event_bus.subscribe_topics) != 1:
        return ModelFrameRefusal(parameter="subscribe_topics", reason=_ONE_COMMAND)
    if contract.event_bus.publish_topics != (contract.terminal_event,):
        return ModelFrameRefusal(parameter="publish_topics", reason=_ONE_END)
    operation = handlers[0]
    if operation.input_model not in {f"{module}.{record}" for record in records}:
        return ModelFrameRefusal(
            method=operation.operation, parameter="input_model", reason=_NOT_A_RECORD
        )
    if operation.output_model not in {f"{module}.{record}" for record in records}:
        return ModelFrameRefusal(
            method=operation.operation, parameter="output_model", reason=_NOT_A_RECORD
        )
    return None


def wire_manifest(
    contract: ModelSwiftContract,
    records: tuple[ModelFrameRecord, ...],
    enums: tuple[ModelFrameEnum, ...],
    unions: tuple[ModelSwiftUnion, ...] = (),
) -> str:
    """
    Everything of a contract that another side can see, as one line of JSON. Two contracts that send and read the same
    have the same text, whatever their descriptions, the order of their fields, the names of their records, enums and
    enum members, and the records and enums of the module that neither model reaches. A member's record is not in
    `records`; it is found in its union only.
    An object with these keys: "name" contract.name; "major" contract.contract_version.major; "command_topic" the one
    subscribed topic; "terminal_event" contract.terminal_event; "operation" the name of the one operation; "input" and
    "output" the FORM of its two models, each found by the part after the last dot.
    FORM of a record: an object with one key per field, its value the list [FORM of the field's type, presence].
    FORM of an enum: the sorted list of its members' texts. FORM of a union: an object with two keys, "by" the union's
    tag and "of" an object with one key per member, the member's word, its value the FORM of the member's record.
    FORM of any other type: its name, as the text it is.
    A record or an enum is written out at every place where it is used and its own name stands nowhere.
    The field's type is taken without a trailing " | None". presence is "required" without that ending, "nullable" with
    it and no default (default is None), "optional" with it and a default.
    Written by json.dumps with sort_keys=True and separators=(",", ":"), without a line end.
    """
    by_name = {record.name: record for record in records}
    enum_by_name = {enum.name: enum for enum in enums}
    union_by_name = {union.name: union for union in unions}

    def record_form(record: ModelFrameRecord) -> dict[str, list[object]]:
        return {
            field.name: [
                form(field.type.removesuffix(" | None")),
                "required"
                if not field.type.endswith(" | None")
                else "nullable"
                if field.default is None
                else "optional",
            ]
            for field in record.fields
        }

    def form(type_name: str) -> object:
        if type_name in by_name:
            return record_form(by_name[type_name])
        if type_name in union_by_name:
            union = union_by_name[type_name]
            return {
                "by": union.tag,
                "of": {
                    member.word: record_form(member.record) for member in union.members
                },
            }
        if type_name in enum_by_name:
            return sorted(text for _, text in enum_by_name[type_name].members)
        return type_name

    operation = contract.handler_routing.handlers[0]
    manifest = {
        "name": contract.name,
        "major": contract.contract_version.major,
        "command_topic": contract.event_bus.subscribe_topics[0],
        "terminal_event": contract.terminal_event,
        "operation": operation.operation,
        "input": form(operation.input_model.rsplit(".", 1)[-1]),
        "output": form(operation.output_model.rsplit(".", 1)[-1]),
    }
    return json.dumps(manifest, sort_keys=True, separators=(",", ":"))


def protocol_text(contract: ModelSwiftContract, stem: str, shape: str) -> str:
    """
    The Swift text of the shape mark, the protocol and the descriptor. STEM is `stem`, MARK is STEM, "Shape_" and the
    first twelve characters of `shape`, IN and OUT the two models of the one operation by the part after their last
    dot, and every L(x) is swift_literal(x). Text, each line ended by "\\n":
    /// The form this contract had when the protocol was written. Another form has another name.
    public enum MARK {}
    (empty line)
    public protocol STEM: Sendable {
        /// Written by hand in the handler's own file: static let builtFor = MARK.self
        static var builtFor: MARK.Type { get }
    (empty line)
        func handle(_ input: IN) async -> OUT
    }
    (empty line)
    public enum STEMDescriptor {
        public static let name = L(contract.name)
        public static let major = contract.contract_version.major
        public static let nodeType = L(contract.node_type)
        public static let operation = L(the operation's name)
        public static let commandTopic = L(the one subscribed topic)
        public static let terminalEvent = L(contract.terminal_event)
        public static let shape = L(shape)
    }
    """
    operation = contract.handler_routing.handlers[0]
    mark = f"{stem}Shape_{shape[:12]}"
    lines = [
        "/// The form this contract had when the protocol was written. Another form has another name.",
        f"public enum {mark} {{}}",
        "",
        f"public protocol {stem}: Sendable {{",
        f"    /// Written by hand in the handler's own file: static let builtFor = {mark}.self",
        f"    static var builtFor: {mark}.Type {{ get }}",
        "",
        f"    func handle(_ input: {operation.input_model.rsplit('.', 1)[-1]}) async -> {operation.output_model.rsplit('.', 1)[-1]}",
        "}",
        "",
        f"public enum {stem}Descriptor {{",
        f"    public static let name = {swift_literal(contract.name)}",
        f"    public static let major = {contract.contract_version.major}",
        f"    public static let nodeType = {swift_literal(contract.node_type)}",
        f"    public static let operation = {swift_literal(operation.operation)}",
        f"    public static let commandTopic = {swift_literal(contract.event_bus.subscribe_topics[0])}",
        f"    public static let terminalEvent = {swift_literal(contract.terminal_event)}",
        f"    public static let shape = {swift_literal(shape)}",
        "}",
    ]
    return "\n".join(lines) + "\n"


def _refused(refusal: ModelFrameRefusal) -> ModelNodeFrameSwiftProtocolResult:
    return ModelNodeFrameSwiftProtocolResult(refusals=(refusal,))


# What the loader raises on a text it cannot read: besides its own errors a date that does not exist, a word behind
# an explicit tag that is none of its values (`!!bool maybe`, `!!int ""`, `!!timestamp x`), a number beyond its range
# and lists nested too deep.
_UNREADABLE: Final = (
    yaml.YAMLError,
    ArithmeticError,
    AttributeError,
    LookupError,
    RecursionError,
    TypeError,
    ValueError,
)


def _read(
    source: str,
) -> tuple[ModelSwiftContract, tuple[str, ...]] | ModelFrameRefusal:
    """The contract and the keys at its top that are not carried, or why it is not one."""
    try:
        document: object = yaml.safe_load(source)
    except _UNREADABLE as exc:
        return ModelFrameRefusal(reason=f"the contract does not parse: {exc}")
    if not isinstance(document, Mapping) or not all(
        isinstance(key, str) for key in document
    ):
        return ModelFrameRefusal(reason=_NOT_A_MAPPING)
    carried = {
        k: v for k, v in document.items() if k in ModelSwiftContract.model_fields
    }
    try:
        # JSON has no tuple: the strict model reads a list as one only from JSON.
        contract = ModelSwiftContract.model_validate_json(json.dumps(carried))
    except ValidationError as exc:
        first = exc.errors()[0]
        return ModelFrameRefusal(
            parameter=".".join(str(part) for part in first["loc"]), reason=first["msg"]
        )
    except (TypeError, ValueError, RecursionError):  # a list that holds itself
        return ModelFrameRefusal(reason=_NOT_JSON)
    return contract, tuple(sorted(set(document).difference(carried)))


class HandlerNodeFrameSwiftProtocol:
    """COMPUTE: write a contract as a Swift protocol, its shape mark and its descriptor; no file, clock or bus."""

    handler_type: Literal["node_handler"] = "node_handler"
    handler_category: Literal["compute"] = "compute"

    def handle(
        self, request: ModelNodeFrameSwiftProtocolRequest
    ) -> ModelNodeFrameSwiftProtocolResult:
        """Write the types and the protocol of one contract, or answer the first refusal."""
        read = _read(request.contract_source)
        if isinstance(read, ModelFrameRefusal):
            return _refused(read)
        contract, not_carried = read
        stem = swift_stem(contract.name, contract.contract_version.major)
        if stem is None:
            return _refused(ModelFrameRefusal(parameter="name", reason=_NAME_FORM))
        types = FRAME_SWIFT.handle(
            ModelNodeFrameSwiftRequest(models_source=request.models_source)
        )
        if types.refusals:
            return _refused(types.refusals[0])
        records = (
            *(record.name for record in types.records),
            *(union.name for union in types.unions),
        )
        refusal = contract_refusal(contract, request.models_module, records)
        if refusal is not None:
            return _refused(refusal)
        ends = (end.record.name for union in types.unions for end in union.members)
        for name in (*records, *(enum.name for enum in types.enums), *ends):
            if name.startswith(stem):
                return _refused(ModelFrameRefusal(method=name, reason=_TAKEN))
        manifest = wire_manifest(contract, types.records, types.enums, types.unions)
        shape = hashlib.sha256(manifest.encode()).hexdigest()
        return ModelNodeFrameSwiftProtocolResult(
            types_source=types.swift_source,
            protocol_source="\n".join((_HEAD, protocol_text(contract, stem, shape))),
            wire_manifest=manifest,
            shape=shape,
            not_carried=not_carried,
        )
