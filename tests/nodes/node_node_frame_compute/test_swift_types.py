# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A contract's records and enums written as Swift types (OMN-28867)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_node_frame_compute.container.container_frame_swift import (
    FRAME_SWIFT,
)
from omnimarket.nodes.node_node_frame_compute.handlers import handler_node_frame_swift
from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_swift import (
    ModelNodeFrameSwiftRequest,
    ModelNodeFrameSwiftResult,
)

pytestmark = pytest.mark.unit

_HEADER = (
    "from __future__ import annotations\n\n"
    "from enum import StrEnum\n"
    "from typing import Annotated\n\n"
    "from pydantic import AwareDatetime, BaseModel, ConfigDict, Field\n\n\n"
)
_SOURCE = (
    _HEADER
    + '''class EnumParcelState(StrEnum):
    """Where a parcel is."""

    ON_THE_WAY = "on the way"
    DEFAULT = 'say "hi" \\\\ \\u00e9\\n'


class ModelParcelPlace(BaseModel):
    """A shelf."""

    shelf_number: int


class ModelParcel(BaseModel):
    """A parcel with every kind of field."""

    model_config = ConfigDict(strict=True)

    parcel_id: str
    in_: bool
    place: ModelParcelPlace
    last_place: ModelParcelPlace | None
    state: EnumParcelState | None = None
    step_2_note: str | None = None
'''
)
_SWIFT = r"""// SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
// SPDX-License-Identifier: MIT
// Written from the contract's models. Do not edit.

public enum EnumParcelState: String, Codable, CaseIterable, Equatable, Sendable {
    case onTheWay = "on the way"
    case `default` = "say \"hi\" \\ \u{E9}\u{A}"

    public init(from decoder: any Decoder) throws {
        let value = try decoder.singleValueContainer()
        let word = try value.decode(String.self)
        guard let found = Self(rawValue: word), found.rawValue.utf8.elementsEqual(word.utf8) else {
            throw DecodingError.dataCorruptedError(in: value, debugDescription: "no word of this list")
        }
        self = found
    }
}

public struct ModelParcelPlace: Codable, Equatable, Sendable {
    public let shelfNumber: Int64

    public init(
        shelfNumber: Int64
    ) {
        self.shelfNumber = shelfNumber
    }

    private enum CodingKeys: String, CodingKey {
        case shelfNumber = "shelf_number"
    }

    public init(from decoder: any Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        self.shelfNumber = try values.decode(Int64.self, forKey: .shelfNumber)
    }

    public func encode(to encoder: any Encoder) throws {
        var values = encoder.container(keyedBy: CodingKeys.self)
        try values.encode(self.shelfNumber, forKey: .shelfNumber)
    }
}

public struct ModelParcel: Codable, Equatable, Sendable {
    public let parcelId: String
    public let `in`: Bool
    public let place: ModelParcelPlace
    public let lastPlace: ModelParcelPlace?
    public let state: EnumParcelState?
    public let step2Note: String?

    public init(
        parcelId: String,
        `in`: Bool,
        place: ModelParcelPlace,
        lastPlace: ModelParcelPlace?,
        state: EnumParcelState? = nil,
        step2Note: String? = nil
    ) {
        self.parcelId = parcelId
        self.`in` = `in`
        self.place = place
        self.lastPlace = lastPlace
        self.state = state
        self.step2Note = step2Note
    }

    private enum CodingKeys: String, CodingKey {
        case parcelId = "parcel_id"
        case `in` = "in_"
        case place = "place"
        case lastPlace = "last_place"
        case state = "state"
        case step2Note = "step_2_note"
    }

    public init(from decoder: any Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        self.parcelId = try values.decode(String.self, forKey: .parcelId)
        self.`in` = try values.decode(Bool.self, forKey: .`in`)
        self.place = try values.decode(ModelParcelPlace.self, forKey: .place)
        self.lastPlace = try values.decode(ModelParcelPlace?.self, forKey: .lastPlace)
        self.state = try values.decodeIfPresent(EnumParcelState.self, forKey: .state)
        self.step2Note = try values.decodeIfPresent(String.self, forKey: .step2Note)
    }

    public func encode(to encoder: any Encoder) throws {
        var values = encoder.container(keyedBy: CodingKeys.self)
        try values.encode(self.parcelId, forKey: .parcelId)
        try values.encode(self.`in`, forKey: .`in`)
        try values.encode(self.place, forKey: .place)
        try values.encode(self.lastPlace, forKey: .lastPlace)
        try values.encodeIfPresent(self.state, forKey: .state)
        try values.encodeIfPresent(self.step2Note, forKey: .step2Note)
    }
}
"""


def _write(source: str) -> ModelNodeFrameSwiftResult:
    return FRAME_SWIFT.handle(ModelNodeFrameSwiftRequest(models_source=source))


def test_every_kind_of_field_is_written_and_the_same_source_gives_the_same_text() -> (
    None
):
    first, second = _write(_SOURCE), _write(_SOURCE)
    assert first.refusals == ()
    assert first.swift_source == _SWIFT
    assert second == first


def test_a_plain_value_that_may_be_null_keeps_its_key_when_read_and_written() -> None:
    text = _write(
        _HEADER
        + "class ModelA(BaseModel):\n    count: int | None\n    note: bool | None = None\n"
    ).swift_source
    assert "self.count = try values.decode(Int64?.self, forKey: .count)\n" in text
    assert "try values.encode(self.count, forKey: .count)\n" in text
    assert "self.note = try values.decodeIfPresent(Bool.self, forKey: .note)\n" in text
    assert "try values.encodeIfPresent(self.note, forKey: .note)\n" in text


_RECORD = _HEADER + "class ModelA(BaseModel):\n"
_ENUM = _HEADER + "class EnumA(StrEnum):\n"


@pytest.mark.parametrize(
    ("source", "method", "parameter", "reason"),
    [
        (
            _RECORD + "    at: AwareDatetime\n",
            "ModelA",
            "at",
            handler_node_frame_swift._TYPE_FORM,
        ),
        (
            _RECORD + "    a: Annotated[str, Field(min_length=2)]\n",
            "ModelA",
            "a",
            handler_node_frame_swift._TYPE_FORM,
        ),
        (
            _RECORD + "    a: float\n",
            "ModelA",
            "a",
            handler_node_frame_swift._TYPE_FORM,
        ),
        (
            _RECORD + "    a: tuple[str, ...] | None\n",
            "ModelA",
            "a",
            handler_node_frame_swift._TYPE_FORM,
        ),
        (
            _RECORD + "    a: None\n",
            "ModelA",
            "a",
            handler_node_frame_swift._TYPE_FORM,
        ),
        (
            _RECORD + '    ok: str\n    a: str = "x"\n',
            "ModelA",
            "a",
            handler_node_frame_swift._DEFAULT_FORM,
        ),
        (
            _RECORD + '    a: str | None = "None"\n',
            "ModelA",
            "a",
            handler_node_frame_swift._DEFAULT_FORM,
        ),
        (
            _RECORD + "    a: str = None\n",
            "ModelA",
            "a",
            handler_node_frame_swift._DEFAULT_FORM,
        ),
        (
            _RECORD + "    a_b: str\n    a__b: float\n",
            "ModelA",
            "a__b",
            handler_node_frame_swift._TWICE,
        ),
        (
            _RECORD + "    größe: float\n",
            "ModelA",
            "größe",
            handler_node_frame_swift._NAME_FORM,
        ),
        (
            _RECORD + "    self_: str\n",
            "ModelA",
            "self_",
            handler_node_frame_swift._NAME_FORM,
        ),
        (
            _ENUM + '    A_B = "1"\n    A__B = "2"\n',
            "EnumA",
            "A__B",
            handler_node_frame_swift._TWICE,
        ),
        (
            _ENUM + '    OK = "1"\n    SELF = "2"\n',
            "EnumA",
            "SELF",
            handler_node_frame_swift._NAME_FORM,
        ),
        (
            _HEADER + "class Date(BaseModel):\n    a: str\n",
            "Date",
            "",
            "a reserved name",
        ),
        (
            _RECORD + "    a: str\n\n\nclass ModelA(BaseModel):\n    b: str\n",
            "ModelA",
            "",
            "a reserved name",
        ),
        (_HEADER + "x = 1\n", "", "", "only imports, records and enums"),
        (_HEADER, "", "", "no record and no enum"),
        (
            "from other import *\n",
            "",
            "",
            "an import the frame does not carry",
        ),
        (
            "from other import str\n\n\nclass ModelA:\n    a: str\n",
            "ModelA",
            "a",
            "an import the frame does not carry",
        ),
        (
            "from other import Base\n\n\nclass ModelA(Base):\n    a: str\n",
            "ModelA",
            "",
            "an import the frame does not carry",
        ),
        (_ENUM + "    A = 1\n", "EnumA", "", "an enum is a StrEnum of text values"),
        (
            _RECORD + "    a: ModelB\n",
            "ModelA",
            "a",
            "a type the tables do not know",
        ),
    ],
)
def test_a_form_outside_the_table_is_refused_by_type_and_field(
    source: str, method: str, parameter: str, reason: str
) -> None:
    result = _write(source)
    assert result.swift_source == ""
    assert [(r.method, r.parameter, r.reason) for r in result.refusals] == [
        (method, parameter, reason)
    ]


def test_a_source_that_does_not_parse_is_refused() -> None:
    (refusal,) = _write("class\n").refusals
    assert refusal.reason.startswith("the source does not parse: ")


@pytest.mark.parametrize(
    ("name", "swift"),
    [
        ("question", "question"),
        ("model_used", "modelUsed"),
        ("MODEL_USED", "modelUsed"),
        ("aB_cD", "abCd"),
        ("_a__b_", "aB"),
        ("class", "`class`"),
        ("repeat_", "`repeat`"),
        ("self", None),
        ("SELF", None),
        ("self_id", "selfId"),
        ("a_1", "a1"),
        ("_1a", None),
        ("__", None),
        ("é_a", None),
        ("a_é", None),
        ("a²", None),
        ("a-b", None),
    ],
)
def test_a_name_has_one_swift_form_or_none(name: str, swift: str | None) -> None:
    assert handler_node_frame_swift.swift_name(name) == swift


@pytest.mark.parametrize(
    ("value", "swift"),
    [
        ("", '""'),
        ("a b~", '"a b~"'),
        ('"', r'"\""'),
        ("\\(x)", r'"\\(x)"'),
        ("\x00\t\x7f", r'"\u{0}\u{9}\u{7F}"'),
        ("é\U0001f600", r'"\u{E9}\u{1F600}"'),
    ],
)
def test_a_text_is_written_so_that_swift_reads_the_same_text(
    value: str, swift: str
) -> None:
    assert handler_node_frame_swift.swift_literal(value) == swift


@pytest.mark.parametrize(
    ("written", "swift"),
    [
        ("str", ("String", False)),
        ("bool | None", ("Bool", True)),
        ("int", ("Int64", False)),
        ("ModelA", ("ModelA", False)),
        ("ModelA | None", ("ModelA", True)),
        ("ModelB", None),
        ("None", None),
        ("str | None | None", None),
        ("list[str]", None),
        ("datetime", None),
        ("str ", None),
    ],
)
def test_a_type_stands_in_the_table_or_has_no_swift_form(
    written: str, swift: tuple[str, bool] | None
) -> None:
    assert handler_node_frame_swift.swift_type(written, frozenset({"ModelA"})) == swift


@pytest.mark.parametrize(
    "second",
    ['LAST = "caf\\u00e9"', 'LAST = "cafe\\u0301"'],
)
def test_two_members_with_one_text_are_refused(second: str) -> None:
    source = (
        _HEADER
        + 'class EnumPlace(StrEnum):\n    FIRST = "caf\\u00e9"\n    NEXT = "cafe"\n    '
        + second
        + "\n"
    )
    result = _write(source)
    assert result.swift_source == ""
    assert [(r.method, r.parameter, r.reason) for r in result.refusals] == [
        ("EnumPlace", "LAST", handler_node_frame_swift._ONE_TEXT)
    ]


def test_a_text_is_written_as_the_contract_holds_it() -> None:
    source = _HEADER + 'class EnumPlace(StrEnum):\n    FIRST = "cafe\\u0301"\n'
    result = _write(source)
    assert result.refusals == ()
    literal = handler_node_frame_swift.swift_literal("cafe\u0301")
    assert literal != handler_node_frame_swift.swift_literal("caf\u00e9")
    assert f"case first = {literal}\n" in result.swift_source


def test_the_first_reason_of_one_member_is_given() -> None:
    source = (
        _HEADER
        + 'class EnumPlace(StrEnum):\n    ON_TOP = "a"\n    on_top = "a"\n    MORE = "a"\n'
    )
    (refusal,) = _write(source).refusals
    assert (refusal.parameter, refusal.reason) == (
        "on_top",
        handler_node_frame_swift._TWICE,
    )


def test_the_contract_names_the_handler_that_runs_in_process() -> None:
    contract = Path(handler_node_frame_swift.__file__).parents[1] / "contract.yaml"
    declared = yaml.safe_load(contract.read_text())["in_process_handlers"]
    handler = type(FRAME_SWIFT)
    assert declared["frame_swift"] == {
        "handler": {"module": handler.__module__, "class": handler.__name__}
    }


# Written out here on purpose: a word that gets lost in the handler's own list must be missed by somebody.
_WORDS = [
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
_TAKEN = [
    "Any",
    "AnyObject",
    "Array",
    "Bool",
    "BooleanLiteralType",
    "FloatLiteralType",
    "IntegerLiteralType",
    "StringLiteralType",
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
    "Hashable",
    "Int",
    "Int64",
    "Never",
    "Optional",
    "Protocol",
    "Self",
    "Sendable",
    "Set",
    "String",
    "Type",
    "Void",
]


@pytest.mark.parametrize("word", _WORDS)
def test_a_word_of_swift_is_written_between_backticks(word: str) -> None:
    assert handler_node_frame_swift.swift_name(word.upper()) == f"`{word}`"


@pytest.mark.parametrize(
    "name",
    [
        *_TAKEN,
        "guard",
        "struct",
        "init",
        "values",
        "decoder",
        "item",
        "str",
        "_",
        "_A",
        "\u00c4A",
        "A\u00e4",
    ],
)
def test_a_type_with_a_name_the_written_text_cannot_hold_is_refused(name: str) -> None:
    for body in ("(BaseModel):\n    a: int\n", '(StrEnum):\n    A = "a"\n'):
        result = _write(f"{_HEADER}class {name}{body}")
        assert [(r.method, r.reason) for r in result.refusals] == [
            (name, "a reserved name")
        ]
    for good in ("Shelf", "S", "Kind2", "Mixed_Name"):
        assert _write(f"{_HEADER}class {good}(BaseModel):\n    a: int\n").refusals == ()
