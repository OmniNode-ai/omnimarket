# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerNodeFrameSwift: write a contract's records and string enums as Swift types (OMN-28867).

COMPUTE, in process: ``handle(ModelNodeFrameSwiftRequest) -> ModelNodeFrameSwiftResult``, declared in the contract
under ``in_process_handlers``. The source is read by the same readers as the Python frame; nothing of it is imported
or run. The same request gives the same bytes. A form the table does not hold is refused by type and field.
"""

from __future__ import annotations

import ast
import re
import unicodedata
from collections.abc import Mapping
from typing import Final, Literal

from omnimarket.nodes.node_node_frame_compute.container.container_frame_compute import (
    foreign_names,
    foreign_use,
    form_names,
    import_table,
    read_enum,
    read_record,
)
from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_compute import (
    ModelFrameEnum,
    ModelFrameRecord,
    ModelFrameRefusal,
)
from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_swift import (
    ModelNodeFrameSwiftRequest,
    ModelNodeFrameSwiftResult,
)

_SCALARS: Final[Mapping[str, str]] = {"str": "String", "bool": "Bool", "int": "Int64"}
_KEYWORDS: Final = frozenset(
    [
        "as",
        "associatedtype",
        "await",
        "break",
        "case",
        "catch",
        "class",
        "continue",
        "default",
        "defer",
        "deinit",
        "do",
        "else",
        "enum",
        "extension",
        "fallthrough",
        "false",
        "fileprivate",
        "for",
        "func",
        "guard",
        "if",
        "import",
        "in",
        "init",
        "inout",
        "internal",
        "is",
        "let",
        "nil",
        "operator",
        "precedencegroup",
        "private",
        "protocol",
        "public",
        "repeat",
        "rethrows",
        "return",
        "static",
        "struct",
        "subscript",
        "super",
        "switch",
        "throw",
        "throws",
        "true",
        "try",
        "typealias",
        "var",
        "where",
        "while",
    ]
)
# A type name begins with a capital: every other name of the written text and nearly every word of Swift does not.
_TYPE_NAME: Final = re.compile(r"[A-Z][A-Za-z0-9_]*")
# Names the written file or the Swift language itself uses for a type; the four literal types are looked up by name
# wherever a literal stands without a type.
_TAKEN_TYPES: Final = frozenset(
    [
        "Any",
        "AnyObject",
        "Array",
        "Bool",
        "BooleanLiteralType",
        "CaseIterable",
        "Character",
        "Codable",
        "CodingKey",
        "CodingKeys",
        "Data",
        "Date",
        "Decodable",
        "Decoder",
        "Dictionary",
        "Double",
        "Encodable",
        "Encoder",
        "Equatable",
        "Error",
        "FloatLiteralType",
        "Hashable",
        "Int",
        "Int64",
        "IntegerLiteralType",
        "Never",
        "Optional",
        "Protocol",
        "Self",
        "Sendable",
        "Set",
        "String",
        "StringLiteralType",
        "Type",
        "Void",
    ]
)
_HEAD: Final = (
    "// SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.\n"
    "// SPDX-License-Identifier: MIT\n"
    "// Written from the contract's models. Do not edit.\n"
)
_TYPE_FORM: Final = "a type the Swift table does not hold"
_DEFAULT_FORM: Final = "a default the Swift table does not hold"
_NAME_FORM: Final = "a name Swift cannot carry"
_TWICE: Final = "two names with one Swift form"
_ONLY: Final = "only imports, records and enums"
_ONE_TEXT: Final = "a text that Swift reads as the text of an earlier member"
_NOT_AN_ENUM: Final = "an enum is a StrEnum of text values"


def swift_name(name: str) -> str | None:
    """
    The Swift form of a Python field or enum member name, or None when Swift cannot carry it.
    Split `name` at "_" and drop the empty parts. The first part in lower case; every further part with its first
    character in upper case and the rest in lower case; all joined. No parts at all, a character that is not an
    ASCII letter or digit, a first character that is a digit, or the result "self": None.
    A result in _KEYWORDS is written between two backticks.
    """
    parts = [part for part in name.split("_") if part]
    if not parts:
        return None
    for part in parts:
        for ch in part:
            if not ("a" <= ch <= "z" or "A" <= ch <= "Z" or "0" <= ch <= "9"):
                return None
    if parts[0][0].isdigit():
        return None
    result = parts[0].lower() + "".join(
        part[0].upper() + part[1:].lower() for part in parts[1:]
    )
    if result == "self":
        return None
    if result in _KEYWORDS:
        return f"`{result}`"
    return result


def swift_literal(value: str) -> str:
    """
    A Swift string literal in double quotes that holds exactly `value`. Character by character: a backslash is
    written as two backslashes, a double quote as backslash and double quote, every other character from U+0020 to
    U+007E as it is, and every other character as \\u{H} with H its code point in upper case hex without leading zeros.
    """
    out: list[str] = ['"']
    for ch in value:
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif " " <= ch <= "~":
            out.append(ch)
        else:
            out.append(f"\\u{{{ord(ch):X}}}")
    out.append('"')
    return "".join(out)


def swift_type(type_text: str, known: frozenset[str]) -> tuple[str, bool] | None:
    """
    The Swift type of a written Python type, without a question mark, and whether the value may be null.
    A key of _SCALARS gives its value and False. A name in `known` gives itself and False. One of these two followed
    by exactly " | None" gives the same type and True. Everything else gives None.
    """
    nullable = type_text.endswith(" | None")
    base = type_text[:-7] if nullable else type_text
    if base in _SCALARS:
        return (_SCALARS[base], nullable)
    if base in known:
        return (base, nullable)
    return None


def swift_enum_text(enum: ModelFrameEnum) -> str | ModelFrameRefusal:
    """
    The Swift enum of a string enum, or the first refusal in member order.
    Refusals, each ModelFrameRefusal(method=enum.name, parameter=the Python member name, reason=...): swift_name of the
    member is None -> _NAME_FORM; its Swift name was given by an earlier member -> _TWICE; its text is, in the form
    unicodedata.normalize("NFC", ...), the text of an earlier member in that form -> _ONE_TEXT. Swift takes two texts
    with that one form for the same text.
    Text, each line ended by "\\n":
    public enum NAME: String, Codable, CaseIterable, Equatable, Sendable {
        case SWIFTNAME = LITERAL
    }
    One case line per member in order, four spaces deep, LITERAL from swift_literal(the member's text).
    """
    seen_names: set[str] = set()
    seen_texts: set[str] = set()
    lines: list[str] = [
        f"public enum {enum.name}: String, Codable, CaseIterable, Equatable, Sendable {{"
    ]
    for member_name, member_text in enum.members:
        s_name = swift_name(member_name)
        if s_name is None:
            return ModelFrameRefusal(
                method=enum.name, parameter=member_name, reason=_NAME_FORM
            )
        if s_name in seen_names:
            return ModelFrameRefusal(
                method=enum.name, parameter=member_name, reason=_TWICE
            )
        seen_names.add(s_name)
        nfc_text = unicodedata.normalize("NFC", member_text)
        if nfc_text in seen_texts:
            return ModelFrameRefusal(
                method=enum.name, parameter=member_name, reason=_ONE_TEXT
            )
        seen_texts.add(nfc_text)
        lines.append(f"    case {s_name} = {swift_literal(member_text)}")
    lines.append("}")
    return "\n".join(lines) + "\n"


def swift_record_text(
    record: ModelFrameRecord, known: frozenset[str]
) -> str | ModelFrameRefusal:
    """
    The Swift struct of a record, or the first refusal in field order.
    Refusals, each ModelFrameRefusal(method=record.name, parameter=the Python field name, reason=...), per field in this
    order: swift_name is None -> _NAME_FORM; its Swift name was given by an earlier field -> _TWICE; swift_type is None
    -> _TYPE_FORM; the field has a default (not None) that is not the text "None", or a default on a type that may not
    be null -> _DEFAULT_FORM.
    Three kinds of field. REQUIRED: may not be null. NULLABLE: may be null, no default; its key must be there.
    OPTIONAL: may be null, default "None"; its key may be absent. TYPE is the Swift type of swift_type, N the Swift
    name, KEY swift_literal(the Python field name). Text, each line ended by "\\n", one line per field in order at every
    place marked *, and the lines of a field's own kind only:
    public struct NAME: Codable, Equatable, Sendable {
        public let N: TYPE                                              * REQUIRED
        public let N: TYPE?                                             * NULLABLE and OPTIONAL
    (empty line)
        public init(
            N: TYPE,                                                    * REQUIRED
            N: TYPE?,                                                   * NULLABLE
            N: TYPE? = nil,                                             * OPTIONAL
        ) {
            self.N = N                                                  *
        }
    (empty line)
        private enum CodingKeys: String, CodingKey {
            case N = KEY                                                *
        }
    (empty line)
        public init(from decoder: any Decoder) throws {
            let values = try decoder.container(keyedBy: CodingKeys.self)
            self.N = try values.decode(TYPE.self, forKey: .N)           * REQUIRED
            self.N = try values.decode(TYPE?.self, forKey: .N)          * NULLABLE
            self.N = try values.decodeIfPresent(TYPE.self, forKey: .N)  * OPTIONAL
        }
    (empty line)
        public func encode(to encoder: any Encoder) throws {
            var values = encoder.container(keyedBy: CodingKeys.self)
            try values.encode(self.N, forKey: .N)                       * REQUIRED and NULLABLE
            try values.encodeIfPresent(self.N, forKey: .N)              * OPTIONAL
        }
    }
    The last parameter line of the first init has no comma. The marks and the blanks before them are not written.
    """
    seen: set[str] = set()
    resolved: list[tuple[str, str, str, bool, str]] = []
    for field in record.fields:
        swift = swift_name(field.name)
        if swift is None:
            return ModelFrameRefusal(
                method=record.name, parameter=field.name, reason=_NAME_FORM
            )
        if swift in seen:
            return ModelFrameRefusal(
                method=record.name, parameter=field.name, reason=_TWICE
            )
        seen.add(swift)
        typed = swift_type(field.type, known)
        if typed is None:
            return ModelFrameRefusal(
                method=record.name, parameter=field.name, reason=_TYPE_FORM
            )
        type_text, nullable = typed
        if field.default is not None and (field.default != "None" or not nullable):
            return ModelFrameRefusal(
                method=record.name, parameter=field.name, reason=_DEFAULT_FORM
            )
        kind = (
            "OPTIONAL"
            if nullable and field.default == "None"
            else ("NULLABLE" if nullable else "REQUIRED")
        )
        resolved.append((field.name, swift, type_text, nullable, kind))
    lines: list[str] = [f"public struct {record.name}: Codable, Equatable, Sendable {{"]
    for _py, swift, type_text, _nullable, kind in resolved:
        lines.append(
            f"    public let {swift}: {type_text}{'?' if kind != 'REQUIRED' else ''}"
        )
    lines.append("")
    lines.append("    public init(")
    for index, (_py, swift, type_text, _nullable, kind) in enumerate(resolved):
        suffix = (
            "? = nil" if kind == "OPTIONAL" else ("?" if kind == "NULLABLE" else "")
        )
        comma = "," if index < len(resolved) - 1 else ""
        lines.append(f"        {swift}: {type_text}{suffix}{comma}")
    lines.append("    ) {")
    for _py, swift, _type_text, _nullable, _kind in resolved:
        lines.append(f"        self.{swift} = {swift}")
    lines.append("    }")
    lines.append("")
    lines.append("    private enum CodingKeys: String, CodingKey {")
    for py, swift, _type_text, _nullable, _kind in resolved:
        lines.append(f"        case {swift} = {swift_literal(py)}")
    lines.append("    }")
    lines.append("")
    lines.append("    public init(from decoder: any Decoder) throws {")
    lines.append("        let values = try decoder.container(keyedBy: CodingKeys.self)")
    for _py, swift, type_text, _nullable, kind in resolved:
        if kind == "REQUIRED":
            lines.append(
                f"        self.{swift} = try values.decode({type_text}.self, forKey: .{swift})"
            )
        elif kind == "NULLABLE":
            lines.append(
                f"        self.{swift} = try values.decode({type_text}?.self, forKey: .{swift})"
            )
        else:
            lines.append(
                f"        self.{swift} = try values.decodeIfPresent({type_text}.self, forKey: .{swift})"
            )
    lines.append("    }")
    lines.append("")
    lines.append("    public func encode(to encoder: any Encoder) throws {")
    lines.append("        var values = encoder.container(keyedBy: CodingKeys.self)")
    for _py, swift, _type_text, _nullable, kind in resolved:
        if kind == "OPTIONAL":
            lines.append(
                f"        try values.encodeIfPresent(self.{swift}, forKey: .{swift})"
            )
        else:
            lines.append(f"        try values.encode(self.{swift}, forKey: .{swift})")
    lines.append("    }")
    lines.append("}")
    return "".join(line + "\n" for line in lines)


def _refused(refusal: ModelFrameRefusal) -> ModelNodeFrameSwiftResult:
    return ModelNodeFrameSwiftResult(refusals=(refusal,))


class HandlerNodeFrameSwift:
    """COMPUTE: write a contract's models as Swift types; no file, clock or bus."""

    handler_type: Literal["node_handler"] = "node_handler"
    handler_category: Literal["compute"] = "compute"

    def handle(self, request: ModelNodeFrameSwiftRequest) -> ModelNodeFrameSwiftResult:
        """Write every declared type in source order, or answer the first refusal."""
        try:
            tree = ast.parse(request.models_source)
        except SyntaxError as exc:
            return _refused(
                ModelFrameRefusal(reason=f"the source does not parse: {exc}")
            )
        declared = frozenset(n.name for n in tree.body if isinstance(n, ast.ClassDef))
        means = form_names(import_table(tree), declared)
        foreign: dict[str, str] = {}
        known: set[str] = set()
        parts: list[str] = []
        records: list[ModelFrameRecord] = []
        enums: list[ModelFrameEnum] = []
        for node in tree.body[1 if ast.get_docstring(tree) else 0 :]:
            if isinstance(node, ast.Import | ast.ImportFrom):
                foreign.update(foreign_names(node))
                if "*" in foreign:
                    return _refused(ModelFrameRefusal(reason=foreign["*"]))
                continue
            if not isinstance(node, ast.ClassDef):
                return _refused(ModelFrameRefusal(reason=_ONLY))
            foreign.pop(node.name, None)
            if (
                _TYPE_NAME.fullmatch(node.name) is None
                or node.name in known
                or node.name in _TAKEN_TYPES
            ):
                return _refused(
                    ModelFrameRefusal(method=node.name, reason="a reserved name")
                )
            base_reason = next(
                filter(None, (foreign_use(base, foreign) for base in node.bases)), None
            )
            if base_reason is not None:
                return _refused(ModelFrameRefusal(method=node.name, reason=base_reason))
            if "StrEnum" in [ast.unparse(base) for base in node.bases]:
                enum = read_enum(node)
                if enum is None:
                    return _refused(
                        ModelFrameRefusal(method=node.name, reason=_NOT_AN_ENUM)
                    )
                enums.append(enum)
                written = swift_enum_text(enum)
            else:
                record, refusal = read_record(node, frozenset(known), foreign, means)
                if refusal is not None or record is None:
                    return _refused(refusal or ModelFrameRefusal(reason=_ONLY))
                records.append(record)
                written = swift_record_text(record, frozenset(known))
            if isinstance(written, ModelFrameRefusal):
                return _refused(written)
            parts.append(written)
            known.add(node.name)
        if not parts:
            return _refused(ModelFrameRefusal(reason="no record and no enum"))
        return ModelNodeFrameSwiftResult(
            swift_source="\n".join((_HEAD, *parts)),
            records=tuple(records),
            enums=tuple(enums),
        )
