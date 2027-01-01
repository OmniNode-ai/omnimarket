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
    ModelSwiftUnion,
    ModelSwiftUnionMember,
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
        "DecodingError",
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
        "NonEmptyText",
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
_UNION_FORM: Final = 'a union is RootModel[Annotated[A | B, Field(discriminator="tag")]] with a docstring and nothing else'
_UNION_MEMBER: Final = "a union's member is a closed record declared above it, once"
_MEMBER_FORM: Final = 'an end of a union is strict, forbids extra fields and has one tag: Literal["word"] without a default'
_MEMBER_ALONE: Final = "a closed record that is no end of a union"
# Where the source binds the names of the two forms; anything else of the same name is not the form.
_UNION_ORIGINS: Final[Mapping[str, str]] = {
    "Annotated": "typing",
    "BaseModel": "pydantic",
    "ConfigDict": "pydantic",
    "Field": "pydantic",
    "Literal": "typing",
    "RootModel": "pydantic",
}
_NON_EMPTY: Final = "Annotated[str, Field(min_length=1)]"
_NON_EMPTY_SWIFT: Final = """/// A text with at least one character: no other value can be made or read.
public struct NonEmptyText: Codable, Equatable, Sendable {
    public let text: String

    public init?(_ text: String) {
        guard !text.unicodeScalars.isEmpty else { return nil }
        self.text = text
    }

    public init(from decoder: any Decoder) throws {
        let value = try decoder.singleValueContainer()
        guard let read = Self(try value.decode(String.self)) else {
            throw DecodingError.dataCorruptedError(in: value, debugDescription: "a text without a character")
        }
        self = read
    }

    public func encode(to encoder: any Encoder) throws {
        var value = encoder.singleValueContainer()
        try value.encode(self.text)
    }
}
"""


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
    (empty line)
        public init(from decoder: any Decoder) throws {
            let value = try decoder.singleValueContainer()
            let word = try value.decode(String.self)
            guard let found = Self(rawValue: word), found.rawValue.utf8.elementsEqual(word.utf8) else {
                throw DecodingError.dataCorruptedError(in: value, debugDescription: "no word of this list")
            }
            self = found
        }
    }
    One case line per member in order, four spaces deep, LITERAL from swift_literal(the member's text). The decoder is
    the same for every enum: Swift alone would take a text that only looks like a word of the list.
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
    lines.append("")
    lines.append("    public init(from decoder: any Decoder) throws {")
    lines.append("        let value = try decoder.singleValueContainer()")
    lines.append("        let word = try value.decode(String.self)")
    lines.append(
        "        guard let found = Self(rawValue: word), found.rawValue.utf8.elementsEqual(word.utf8) else {"
    )
    lines.append(
        '            throw DecodingError.dataCorruptedError(in: value, debugDescription: "no word of this list")'
    )
    lines.append("        }")
    lines.append("        self = found")
    lines.append("    }")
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


def swift_union_text(union: ModelSwiftUnion) -> str | ModelFrameRefusal:
    """
    The Swift enum of a union, or the first refusal in member order. Its members' structs are written elsewhere.
    Refusals, each ModelFrameRefusal(method=union.name, parameter=the member's record.name, reason=...), per member in
    this order: swift_name(the member's word) is None -> _NAME_FORM; that Swift name was given by an earlier member ->
    _TWICE; the word is, in the form unicodedata.normalize("NFC", ...), an earlier word in that form -> _ONE_TEXT.
    CASE is swift_name(the word), RECORD the member's record.name, WORD swift_literal(the word), TAG
    swift_literal(union.tag), FIELDS the swift_literal of union.tag and then of every Python field name of the record in
    order, joined by ", ". Text, each line ended by "\\n", a line marked * once per member in order:
    public enum NAME: Codable, Equatable, Sendable {
        case CASE(RECORD)                                               *
    (empty line)
        private struct CodingKeys: CodingKey {
            let stringValue: String
            var intValue: Int? { nil }
            init(stringValue: String) { self.stringValue = stringValue }
            init?(intValue: Int) { nil }
        }
    (empty line)
        public init(from decoder: any Decoder) throws {
            let values = try decoder.container(keyedBy: CodingKeys.self)
            let tag = CodingKeys(stringValue: TAG)
            let word = try values.decode(String.self, forKey: tag)
            func holds(_ text: String, _ names: [String]) -> Bool {
                word.utf8.elementsEqual(text.utf8)
                    && values.allKeys.allSatisfy { key in names.contains { $0.utf8.elementsEqual(key.stringValue.utf8) } }
            }
            if holds(WORD, [FIELDS]) {                                  FIRST member
                self = .CASE(try RECORD(from: decoder))
            } else if holds(WORD, [FIELDS]) {                           every further member
                self = .CASE(try RECORD(from: decoder))
            } else {
                throw DecodingError.dataCorruptedError(
                    forKey: tag, in: values, debugDescription: "no end of this name, or a field that does not belong to it")
            }
        }
    (empty line)
        public func encode(to encoder: any Encoder) throws {
            var values = encoder.container(keyedBy: CodingKeys.self)
            let tag = CodingKeys(stringValue: TAG)
            switch self {
            case .CASE(let one):                                        *
                try values.encode(WORD, forKey: tag)                    *
                try one.encode(to: encoder)                             *
            }
        }
    }
    In `switch` the three lines of a member stand together. The marks and the blanks before them are not written.
    """
    seen_names: set[str] = set()
    seen_words: set[str] = set()
    resolved: list[tuple[str, str, str, str]] = []
    for member in union.members:
        case = swift_name(member.word)
        if case is None:
            return ModelFrameRefusal(
                method=union.name, parameter=member.record.name, reason=_NAME_FORM
            )
        if case in seen_names:
            return ModelFrameRefusal(
                method=union.name, parameter=member.record.name, reason=_TWICE
            )
        seen_names.add(case)
        nfc_word = unicodedata.normalize("NFC", member.word)
        if nfc_word in seen_words:
            return ModelFrameRefusal(
                method=union.name, parameter=member.record.name, reason=_ONE_TEXT
            )
        seen_words.add(nfc_word)
        fields = ", ".join(
            [swift_literal(union.tag)]
            + [swift_literal(field.name) for field in member.record.fields]
        )
        resolved.append((case, member.record.name, swift_literal(member.word), fields))
    tag = swift_literal(union.tag)
    lines: list[str] = [f"public enum {union.name}: Codable, Equatable, Sendable {{"]
    for case, record_name, _word, _fields in resolved:
        lines.append(f"    case {case}({record_name})")
    lines.append("")
    lines.append("    private struct CodingKeys: CodingKey {")
    lines.append("        let stringValue: String")
    lines.append("        var intValue: Int? { nil }")
    lines.append("        init(stringValue: String) { self.stringValue = stringValue }")
    lines.append("        init?(intValue: Int) { nil }")
    lines.append("    }")
    lines.append("")
    lines.append("    public init(from decoder: any Decoder) throws {")
    lines.append("        let values = try decoder.container(keyedBy: CodingKeys.self)")
    lines.append(f"        let tag = CodingKeys(stringValue: {tag})")
    lines.append("        let word = try values.decode(String.self, forKey: tag)")
    lines.append("        func holds(_ text: String, _ names: [String]) -> Bool {")
    lines.append("            word.utf8.elementsEqual(text.utf8)")
    lines.append(
        "                && values.allKeys.allSatisfy { key in names.contains { $0.utf8.elementsEqual(key.stringValue.utf8) } }"
    )
    lines.append("        }")
    for index, (case, record_name, word, fields) in enumerate(resolved):
        keyword = "if" if index == 0 else "} else if"
        lines.append(f"        {keyword} holds({word}, [{fields}]) {{")
        lines.append(f"            self = .{case}(try {record_name}(from: decoder))")
    lines.append("        } else {")
    lines.append("            throw DecodingError.dataCorruptedError(")
    lines.append(
        '                forKey: tag, in: values, debugDescription: "no end of this name, or a field that does not belong to it")'
    )
    lines.append("        }")
    lines.append("    }")
    lines.append("")
    lines.append("    public func encode(to encoder: any Encoder) throws {")
    lines.append("        var values = encoder.container(keyedBy: CodingKeys.self)")
    lines.append(f"        let tag = CodingKeys(stringValue: {tag})")
    lines.append("        switch self {")
    for case, _record_name, word, _fields in resolved:
        lines.append(f"        case .{case}(let one):")
        lines.append(f"            try values.encode({word}, forKey: tag)")
        lines.append("            try one.encode(to: encoder)")
    lines.append("        }")
    lines.append("    }")
    lines.append("}")
    return "\n".join(lines) + "\n"


def _own(
    names: frozenset[str],
    imports: Mapping[str, frozenset[tuple[int, str, str, str]]],
    declared: frozenset[str],
) -> bool:
    """Whether each of `names` is bound in the source by its one import in _UNION_ORIGINS and by nothing else."""
    return not names.intersection(declared) and all(
        imports.get(name) == frozenset({(0, _UNION_ORIGINS[name], name, "")})
        for name in names
    )


def _is_root_model(base: ast.expr) -> bool:
    """Whether a base is the name RootModel itself, with or without its one subscript."""
    head = base.value if isinstance(base, ast.Subscript) else base
    return isinstance(head, ast.Name) and head.id == "RootModel"


def _is_closed(node: ast.ClassDef) -> bool:
    """Whether a class says anything about fields it does not declare."""
    return any(
        isinstance(part, ast.Assign)
        and ast.unparse(part.targets[0]) == "model_config"
        and "extra" in ast.unparse(part.value)
        for part in node.body
    )


def _read_member(node: ast.ClassDef) -> tuple[str, str, ast.ClassDef] | None:
    """
    The tag field, its word and the class without tag and without `extra`, as the record reader knows it; None for
    a generic class and every other form than: model_config first, exactly strict=True and extra="forbid"; one field
    that is a Literal of one text without a default, its name given to no other field.
    """
    body = node.body[1 if ast.get_docstring(node, clean=False) is not None else 0 :]
    if node.type_params or ast.unparse(body[0]) not in (
        "model_config = ConfigDict(strict=True, extra='forbid')",
        "model_config = ConfigDict(extra='forbid', strict=True)",
    ):
        return None
    tags: list[tuple[ast.stmt, str, str]] = []
    for part in body[1:]:
        if (
            isinstance(part, ast.AnnAssign)
            and isinstance(part.target, ast.Name)
            and isinstance(part.annotation, ast.Subscript)
            and ast.unparse(part.annotation.value) == "Literal"
        ):
            word = part.annotation.slice
            if (
                part.value is not None
                or not isinstance(word, ast.Constant)
                or not isinstance(word.value, str)
                or any("\ud800" <= ch <= "\udfff" for ch in word.value)
            ):
                return None
            tags.append((part, part.target.id, word.value))
    if len(tags) != 1:
        return None
    line, tag, text = tags[0]
    rest = [part for part in body[1:] if part is not line]
    if any(
        isinstance(part, ast.AnnAssign) and ast.unparse(part.target) == tag
        for part in rest
    ):
        return None
    strict = ast.parse("model_config = ConfigDict(strict=True)").body
    return (
        tag,
        text,
        ast.ClassDef(
            name=node.name,
            bases=node.bases,
            keywords=node.keywords,
            body=[*strict, *rest],
            decorator_list=node.decorator_list,
            type_params=[],
        ),
    )


def _read_union(
    node: ast.ClassDef, ends: Mapping[str, tuple[str, ModelSwiftUnionMember]]
) -> ModelSwiftUnion | ModelFrameRefusal:
    """A class over RootModel as a union of the closed records in `ends`, or the refusal by name."""
    form = ModelFrameRefusal(method=node.name, reason=_UNION_FORM)
    base = node.bases[0]
    if (
        len(node.bases) != 1
        or node.keywords
        or node.decorator_list
        or node.type_params
        or len(node.body) != 1
        or ast.get_docstring(node) is None
        or not isinstance(base, ast.Subscript)
        or not isinstance(base.slice, ast.Subscript)
        or ast.unparse(base.slice.value) != "Annotated"
        or not isinstance(base.slice.slice, ast.Tuple)
        or len(base.slice.slice.elts) != 2
    ):
        return form
    choice, field = base.slice.slice.elts
    if (
        not isinstance(field, ast.Call)
        or ast.unparse(field.func) != "Field"
        or field.args
        or [key.arg for key in field.keywords] != ["discriminator"]
        or not isinstance(field.keywords[0].value, ast.Constant)
        or not isinstance(field.keywords[0].value.value, str)
    ):
        return form
    tag = field.keywords[0].value.value
    names: list[str] = []
    while isinstance(choice, ast.BinOp) and isinstance(choice.op, ast.BitOr):
        names.insert(0, ast.unparse(choice.right))
        choice = choice.left
    names.insert(0, ast.unparse(choice))
    if len(names) < 2:
        return form
    for index, name in enumerate(names):
        if name not in ends or name in names[:index] or ends[name][0] != tag:
            return ModelFrameRefusal(
                method=node.name, parameter=name, reason=_UNION_MEMBER
            )
    return ModelSwiftUnion(
        name=node.name, tag=tag, members=tuple(ends[name][1] for name in names)
    )


def _write_record(
    record: ModelFrameRecord, known: frozenset[str]
) -> tuple[str | ModelFrameRefusal, bool]:
    """The struct of a record whose texts of at least one character have their own type, and whether it has one."""
    fields = tuple(
        field.model_copy(
            update={"type": field.type.replace(_NON_EMPTY, "NonEmptyText")}
        )
        for field in record.fields
    )
    return (
        swift_record_text(
            record.model_copy(update={"fields": fields}), known | {"NonEmptyText"}
        ),
        fields != record.fields,
    )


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
        imports = import_table(tree)
        means = form_names(imports, declared)
        foreign: dict[str, str] = {}
        known: set[str] = set()
        parts: list[str] = []
        records: list[ModelFrameRecord] = []
        enums: list[ModelFrameEnum] = []
        unions: list[ModelSwiftUnion] = []
        ends: dict[str, tuple[str, ModelSwiftUnionMember]] = {}
        written_names: set[str] = set()
        filled = False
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
                or node.name in written_names
                or node.name in _TAKEN_TYPES
            ):
                return _refused(
                    ModelFrameRefusal(method=node.name, reason="a reserved name")
                )
            written_names.add(node.name)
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
                known.add(node.name)
            elif node.bases and _is_root_model(node.bases[0]):
                if not _own(
                    frozenset({"Annotated", "Field", "RootModel"}), imports, declared
                ):
                    return _refused(
                        ModelFrameRefusal(method=node.name, reason=_UNION_FORM)
                    )
                union = _read_union(node, ends)
                if isinstance(union, ModelFrameRefusal):
                    return _refused(union)
                unions.append(union)
                written = swift_union_text(union)
            else:
                end = _read_member(node) if _is_closed(node) else None
                if _is_closed(node) and (
                    end is None
                    or not _own(
                        frozenset({"BaseModel", "ConfigDict", "Literal"}),
                        imports,
                        declared,
                    )
                ):
                    return _refused(
                        ModelFrameRefusal(method=node.name, reason=_MEMBER_FORM)
                    )
                record, refusal = read_record(
                    node if end is None else end[2], frozenset(known), foreign, means
                )
                if refusal is not None or record is None:
                    return _refused(refusal or ModelFrameRefusal(reason=_ONLY))
                written, has_text = _write_record(record, frozenset(known))
                filled = filled or has_text
                if end is None:
                    records.append(record)
                    known.add(node.name)
                else:
                    ends[node.name] = (
                        end[0],
                        ModelSwiftUnionMember(word=end[1], record=record),
                    )
            if isinstance(written, ModelFrameRefusal):
                return _refused(written)
            parts.append(written)
        if not parts:
            return _refused(ModelFrameRefusal(reason="no record and no enum"))
        used = {member.record.name for union in unions for member in union.members}
        for name in ends:
            if name not in used:
                return _refused(ModelFrameRefusal(method=name, reason=_MEMBER_ALONE))
        if filled:
            parts.insert(0, _NON_EMPTY_SWIFT)
        return ModelNodeFrameSwiftResult(
            swift_source="\n".join((_HEAD, *parts)),
            records=tuple(records),
            enums=tuple(enums),
            unions=tuple(unions),
        )
