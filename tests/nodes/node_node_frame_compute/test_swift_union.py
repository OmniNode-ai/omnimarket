# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An end that is one of several records, written as a Swift enum (OMN-28867)."""

from __future__ import annotations

import json
import re

import pytest
import yaml

from omnimarket.nodes.node_node_frame_compute.container.container_frame_swift import (
    FRAME_SWIFT,
)
from omnimarket.nodes.node_node_frame_compute.container.container_frame_swift_protocol import (
    FRAME_SWIFT_PROTOCOL,
)
from omnimarket.nodes.node_node_frame_compute.handlers import (
    handler_node_frame_swift as types,
)
from omnimarket.nodes.node_node_frame_compute.handlers import (
    handler_node_frame_swift_protocol as written,
)
from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_compute import (
    ModelFrameEnum,
    ModelFrameField,
    ModelFrameRecord,
    ModelFrameRefusal,
)
from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_swift import (
    ModelNodeFrameSwiftRequest,
    ModelNodeFrameSwiftResult,
    ModelSwiftUnion,
    ModelSwiftUnionMember,
)
from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_swift_protocol import (
    ModelNodeFrameSwiftProtocolRequest,
    ModelNodeFrameSwiftProtocolResult,
    ModelSwiftContract,
)

pytestmark = pytest.mark.unit

_TEXT = "Annotated[str, Field(min_length=1)]"
_HEAD = (
    "from enum import StrEnum\n"
    "from typing import Annotated, Literal\n\n"
    "from pydantic import BaseModel, ConfigDict, Field, RootModel\n\n\n"
)
_CONFIG = '    model_config = ConfigDict(strict=True, extra="forbid")\n\n'
_MOVED = (
    'class ModelParcelMoved(BaseModel):\n    """It stands there."""\n\n'
    + _CONFIG
    + f'    outcome: Literal["moved"]\n    place: {_TEXT}\n    note: {_TEXT} | None\n    seen_by: str | None = None\n\n\n'
)
_LOST = (
    'class ModelParcelLost(BaseModel):\n    """Nobody has it."""\n\n'
    + _CONFIG
    + '    reason: str\n    outcome: Literal["not_found"]\n\n\n'
)
_END = (
    "class ModelParcelEnd(\n"
    '    RootModel[Annotated[ModelParcelMoved | ModelParcelLost, Field(discriminator="outcome")]]\n'
    '):\n    """One end."""\n'
)
_MODELS = _HEAD + _MOVED + _LOST + _END


def _field(name: str, type_: str, default: str | None = None) -> ModelFrameField:
    return ModelFrameField(name=name, type=type_, default=default)


def _member(word: str, name: str, *fields: ModelFrameField) -> ModelSwiftUnionMember:
    return ModelSwiftUnionMember(
        word=word, record=ModelFrameRecord(name=name, fields=fields, strict=True)
    )


_UNION = ModelSwiftUnion(
    name="ModelParcelEnd",
    tag="outcome",
    members=(
        _member(
            "moved",
            "ModelParcelMoved",
            _field("place", _TEXT),
            _field("note", f"{_TEXT} | None"),
            _field("seen_by", "str | None", "None"),
        ),
        _member("not_found", "ModelParcelLost", _field("reason", "str")),
    ),
)
_START = """    private struct CodingKeys: CodingKey {
        let stringValue: String
        var intValue: Int? { nil }
        init(stringValue: String) { self.stringValue = stringValue }
        init?(intValue: Int) { nil }
    }

    public init(from decoder: any Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        let tag = CodingKeys(stringValue: @TAG@)
        let word = try values.decode(String.self, forKey: tag)
        func holds(_ text: String, _ names: [String]) -> Bool {
            word.utf8.elementsEqual(text.utf8)
                && values.allKeys.allSatisfy { key in names.contains { $0.utf8.elementsEqual(key.stringValue.utf8) } }
        }
"""
_MIDDLE = """        } else {
            throw DecodingError.dataCorruptedError(
                forKey: tag, in: values, debugDescription: "no end of this name, or a field that does not belong to it")
        }
    }

    public func encode(to encoder: any Encoder) throws {
        var values = encoder.container(keyedBy: CodingKeys.self)
        let tag = CodingKeys(stringValue: @TAG@)
        switch self {
"""
_SWIFT = (
    """public enum ModelParcelEnd: Codable, Equatable, Sendable {
    case moved(ModelParcelMoved)
    case notFound(ModelParcelLost)

"""
    + _START.replace("@TAG@", '"outcome"')
    + """        if holds("moved", ["outcome", "place", "note", "seen_by"]) {
            self = .moved(try ModelParcelMoved(from: decoder))
        } else if holds("not_found", ["outcome", "reason"]) {
            self = .notFound(try ModelParcelLost(from: decoder))
"""
    + _MIDDLE.replace("@TAG@", '"outcome"')
    + """        case .moved(let one):
            try values.encode("moved", forKey: tag)
            try one.encode(to: encoder)
        case .notFound(let one):
            try values.encode("not_found", forKey: tag)
            try one.encode(to: encoder)
        }
    }
}
"""
)


def _write(source: str) -> ModelNodeFrameSwiftResult:
    return FRAME_SWIFT.handle(ModelNodeFrameSwiftRequest(models_source=source))


def test_union_text_of_two_ends() -> None:
    assert types.swift_union_text(_UNION) == _SWIFT


def test_union_text_of_four_ends_with_words_swift_reads_in_its_own_way() -> None:
    union = ModelSwiftUnion(
        name="E",
        tag='the "tag"',
        members=(
            _member("default", "A", _field("x", "int")),
            _member("TWO_words", "B", _field("y_z", "bool"), _field("in", "str")),
            _member("three", "C", _field("x", "int")),
            _member("four", "A2", _field("x", "int")),
        ),
    )
    tag = r'"the \"tag\""'
    assert types.swift_union_text(union) == (
        "public enum E: Codable, Equatable, Sendable {\n"
        "    case `default`(A)\n    case twoWords(B)\n    case three(C)\n    case four(A2)\n\n"
        + _START.replace("@TAG@", tag)
        + f'        if holds("default", [{tag}, "x"]) {{\n            self = .`default`(try A(from: decoder))\n'
        f'        }} else if holds("TWO_words", [{tag}, "y_z", "in"]) {{\n            self = .twoWords(try B(from: decoder))\n'
        f'        }} else if holds("three", [{tag}, "x"]) {{\n            self = .three(try C(from: decoder))\n'
        f'        }} else if holds("four", [{tag}, "x"]) {{\n            self = .four(try A2(from: decoder))\n'
        + _MIDDLE.replace("@TAG@", tag)
        + "".join(
            f"        case .{case}(let one):\n"
            f'            try values.encode("{word}", forKey: tag)\n'
            "            try one.encode(to: encoder)\n"
            for case, word in (
                ("`default`", "default"),
                ("twoWords", "TWO_words"),
                ("three", "three"),
                ("four", "four"),
            )
        )
        + "        }\n    }\n}\n"
    )


@pytest.mark.parametrize(
    ("words", "record", "reason"),
    [
        (("a", "b-c"), "M1", types._NAME_FORM),
        (("self", "b"), "M0", types._NAME_FORM),
        (("a", "1b"), "M1", types._NAME_FORM),
        (("a", "\u212a"), "M1", types._NAME_FORM),
        (("a_b", "c", "A__B"), "M2", types._TWICE),
        (("a", "b", "a"), "M2", types._TWICE),
        (("a_b", "b-c", "A_B"), "M1", types._NAME_FORM),
    ],
)
def test_union_text_refuses_the_first_word_swift_cannot_carry(
    words: tuple[str, ...], record: str, reason: str
) -> None:
    union = ModelSwiftUnion(
        name="ModelEnd",
        tag="t",
        members=tuple(
            _member(word, f"M{index}", _field("x", "str"))
            for index, word in enumerate(words)
        ),
    )
    assert types.swift_union_text(union) == ModelFrameRefusal(
        method="ModelEnd", parameter=record, reason=reason
    )


def test_list_text_has_a_decoder_that_compares_bytes() -> None:
    assert types.swift_enum_text(
        ModelFrameEnum(name="EnumA", members=(("OK", "OK"), ("IN_", 'say "in"')))
    ) == (
        "public enum EnumA: String, Codable, CaseIterable, Equatable, Sendable {\n"
        '    case ok = "OK"\n'
        '    case `in` = "say \\"in\\""\n'
        "\n"
        "    public init(from decoder: any Decoder) throws {\n"
        "        let value = try decoder.singleValueContainer()\n"
        "        let word = try value.decode(String.self)\n"
        "        guard let found = Self(rawValue: word), found.rawValue.utf8.elementsEqual(word.utf8) else {\n"
        '            throw DecodingError.dataCorruptedError(in: value, debugDescription: "no word of this list")\n'
        "        }\n"
        "        self = found\n"
        "    }\n"
        "}\n"
    )


def test_the_ends_are_written_without_their_tag_and_the_union_behind_them() -> None:
    result = _write(_MODELS)
    assert result.refusals == ()
    assert result.unions == (_UNION,)
    assert result.records == ()
    text = result.swift_source
    assert text.endswith("\n" + _SWIFT)
    assert text.index(types._NON_EMPTY_SWIFT) < text.index(
        "public struct ModelParcelMoved"
    )
    assert "    public let place: NonEmptyText\n" in text
    assert "    public let note: NonEmptyText?\n" in text
    assert text.count("outcome") == _SWIFT.count("outcome")


def test_a_text_with_a_character_is_its_own_type() -> None:
    assert types._NON_EMPTY_SWIFT == (
        "/// A text with at least one character: no other value can be made or read.\n"
        "public struct NonEmptyText: Codable, Equatable, Sendable {\n"
        "    public let text: String\n"
        "\n"
        "    public init?(_ text: String) {\n"
        "        guard !text.unicodeScalars.isEmpty else { return nil }\n"
        "        self.text = text\n"
        "    }\n"
        "\n"
        "    public init(from decoder: any Decoder) throws {\n"
        "        let value = try decoder.singleValueContainer()\n"
        "        guard let read = Self(try value.decode(String.self)) else {\n"
        '            throw DecodingError.dataCorruptedError(in: value, debugDescription: "a text without a character")\n'
        "        }\n"
        "        self = read\n"
        "    }\n"
        "\n"
        "    public func encode(to encoder: any Encoder) throws {\n"
        "        var value = encoder.singleValueContainer()\n"
        "        try value.encode(self.text)\n"
        "    }\n"
        "}\n"
    )


def test_a_source_without_such_a_text_gets_no_type_for_it() -> None:
    assert "NonEmptyText" not in _write(_MODELS.replace(_TEXT, "str")).swift_source


@pytest.mark.parametrize(
    "new",
    [
        "RootModel[ModelParcelMoved | ModelParcelLost]",
        'RootModel[Annotated[ModelParcelMoved | ModelParcelLost, Field(discriminator="outcome", title="t")]]',
        'RootModel[Annotated[ModelParcelMoved | ModelParcelLost, Field("x", discriminator="outcome")]]',
        "RootModel[Annotated[ModelParcelMoved | ModelParcelLost, Field(discriminator=1)]]",
        "RootModel[Annotated[ModelParcelMoved | ModelParcelLost, Field()]]",
        'RootModel[Annotated[ModelParcelMoved | ModelParcelLost, Fields(discriminator="outcome")]]',
        'RootModel[Annotated[ModelParcelMoved, Field(discriminator="outcome")]]',
        "RootModel[Annotated[ModelParcelMoved]]",
        "RootModel[Annotated[ModelParcelMoved | ModelParcelLost, Field(discriminator=outcome)]]",
        'RootModel[Annotated[ModelParcelMoved | ModelParcelLost, Field(discriminator="outcome"), 1]]',
        'RootModel[Optional[ModelParcelMoved | ModelParcelLost, Field(discriminator="outcome")]]',
        'RootModel[Annotated[ModelParcelMoved | ModelParcelLost, Field(discriminator="outcome")]], BaseModel',
        'RootModel[Annotated[ModelParcelMoved | ModelParcelLost, Field(discriminator="outcome")]], frozen=True',
    ],
)
def test_a_union_of_another_form_is_refused(new: str) -> None:
    old = 'RootModel[Annotated[ModelParcelMoved | ModelParcelLost, Field(discriminator="outcome")]]'
    assert _MODELS.count(old) == 1
    result = _write(_MODELS.replace(old, new))
    assert result.swift_source == ""
    assert result.refusals == (
        ModelFrameRefusal(method="ModelParcelEnd", reason=types._UNION_FORM),
    )


@pytest.mark.parametrize(
    "base", ["RootModelBox", "RootModel_", "RootModel.Box", "RootModel[str].Box"]
)
def test_a_base_whose_name_only_starts_with_root_model_is_no_union(base: str) -> None:
    source = _MODELS.replace("    RootModel[", f"    {base}[")
    assert source != _MODELS
    result = _write(source)
    assert result.swift_source == ""
    assert result.unions == ()
    assert [refusal.method for refusal in result.refusals] == ["ModelParcelEnd"]
    assert result.refusals[0].reason != types._UNION_FORM
    protocol = _protocol(
        source + "\n\nclass ModelMove(BaseModel):\n    parcel_id: str\n"
    )
    assert protocol.protocol_source == ""
    assert protocol.shape == ""


@pytest.mark.parametrize(
    "source",
    [
        _MODELS.replace('    """One end."""\n', "    pass\n"),
        _MODELS + "\n    extra: int = 1\n",
        _MODELS.replace("class ModelParcelEnd(", "@decorated\nclass ModelParcelEnd("),
        _MODELS.replace("class ModelParcelEnd(", "class ModelParcelEnd[T]("),
        _MODELS.replace("Field, RootModel", "Field")
        + "\n\nclass RootModel(BaseModel):\n    a: str\n",
        _MODELS.replace(
            "from typing import Annotated, Literal", "from typing import Literal"
        ),
        _MODELS.replace("Field, RootModel", "Field as F, Field, RootModel").replace(
            "Field as F, Field", "Fields as Field"
        ),
    ],
    ids=[str(n) for n in range(7)],
)
def test_a_union_with_more_in_it_or_with_other_names_is_refused(source: str) -> None:
    assert source != _MODELS
    result = _write(source)
    assert result.swift_source == ""
    assert len(result.refusals) == 1


@pytest.mark.parametrize(
    ("source", "parameter"),
    [
        (_HEAD + _MOVED + _END + "\n\n" + _LOST, "ModelParcelLost"),
        (
            _MODELS.replace(
                "ModelParcelMoved | ModelParcelLost", "ModelParcelMoved | str"
            ),
            "str",
        ),
        (
            _MODELS.replace(
                "ModelParcelMoved | ModelParcelLost",
                "ModelParcelMoved | ModelParcelLost | ModelParcelMoved",
            ),
            "ModelParcelMoved",
        ),
        (
            _MODELS.replace('discriminator="outcome"', 'discriminator="end"'),
            "ModelParcelMoved",
        ),
        (
            _MODELS.replace(
                '    outcome: Literal["not_found"]', '    end: Literal["not_found"]'
            ),
            "ModelParcelLost",
        ),
        (
            _MODELS.replace(
                "ModelParcelMoved | ModelParcelLost", "ModelParcelMoved | ModelOpen"
            ).replace(
                "class ModelParcelLost(",
                "class ModelOpen(BaseModel):\n    a: str\n\n\nclass ModelParcelLost(",
            ),
            "ModelOpen",
        ),
    ],
    ids=[str(n) for n in range(6)],
)
def test_a_union_takes_only_closed_records_above_it_once_with_its_tag(
    source: str, parameter: str
) -> None:
    assert source != _MODELS
    assert _write(source).refusals == (
        ModelFrameRefusal(
            method="ModelParcelEnd", parameter=parameter, reason=types._UNION_MEMBER
        ),
    )


@pytest.mark.parametrize(
    "lost",
    [
        _LOST.replace("strict=True, ", ""),
        _LOST.replace('extra="forbid"', 'extra="ignore"'),
        _LOST.replace('extra="forbid"', 'extra="forbid", frozen=True'),
        _LOST.replace('Literal["not_found"]', 'Literal["not_found"] = "not_found"'),
        _LOST.replace('Literal["not_found"]', 'Literal["not_found", "gone"]'),
        _LOST.replace('Literal["not_found"]', "Literal[1]"),
        _LOST.replace('Literal["not_found"]', 'Literal["\\ud800"]'),
        _LOST.replace('Literal["not_found"]', "str"),
        _LOST.replace("    reason: str\n", '    reason: Literal["x"]\n'),
        _LOST.replace("    reason: str\n", "    outcome: str\n"),
        _LOST.replace(_CONFIG, "").replace(
            "\n\n\n", "\n" + _CONFIG.rstrip() + "\n\n\n"
        ),
    ],
    ids=[str(n) for n in range(11)],
)
def test_an_end_of_another_form_is_refused(lost: str) -> None:
    assert lost != _LOST
    result = _write(_HEAD + _MOVED + lost + _END)
    assert result.swift_source == ""
    assert result.refusals == (
        ModelFrameRefusal(method="ModelParcelLost", reason=types._MEMBER_FORM),
    )


def test_an_end_uses_the_literal_of_typing() -> None:
    source = _MODELS.replace("import Annotated, Literal", "import Annotated").replace(
        "import BaseModel", "import Literal, BaseModel"
    )
    assert _write(source).refusals == (
        ModelFrameRefusal(method="ModelParcelMoved", reason=types._MEMBER_FORM),
    )


@pytest.mark.parametrize(
    ("name", "method", "reason"),
    [
        ("Annotated", "ModelParcelEnd", types._UNION_FORM),
        ("Field", "ModelParcelEnd", types._UNION_FORM),
        ("RootModel", "ModelParcelEnd", types._UNION_FORM),
        ("BaseModel", "ModelParcelMoved", types._MEMBER_FORM),
        ("ConfigDict", "ModelParcelMoved", types._MEMBER_FORM),
        ("Literal", "ModelParcelMoved", types._MEMBER_FORM),
    ],
)
def test_each_name_of_the_two_forms_is_bound_by_its_import_alone(
    name: str, method: str, reason: str
) -> None:
    source = _MODELS.replace(_TEXT, "str") + f"\n\nclass {name}:\n    pass\n"
    assert _write(source).refusals == (ModelFrameRefusal(method=method, reason=reason),)


@pytest.mark.parametrize(
    "name", ["Annotated", "BaseModel", "ConfigDict", "Field", "Literal", "RootModel"]
)
def test_each_name_of_the_two_forms_comes_from_its_own_module(name: str) -> None:
    head, rest = _MODELS.replace(_TEXT, "str").split("\n\n\n", 1)
    lines = [
        re.sub(rf"\b{name}\b,? ?", "", line).rstrip(", ") for line in head.split("\n")
    ]
    source = "\n".join([*lines, f"from elsewhere import {name}"]) + "\n\n\n" + rest
    result = _write(source)
    assert result.swift_source == ""
    assert len(result.refusals) == 1


def test_the_two_settings_of_an_end_stand_in_either_order() -> None:
    other = _MODELS.replace(
        'strict=True, extra="forbid"', 'extra="forbid", strict=True'
    )
    assert other != _MODELS
    assert _write(other).swift_source == _write(_MODELS).swift_source != ""


@pytest.mark.parametrize(
    "new",
    [
        "@decorated\nclass ModelParcelLost(BaseModel):",
        "class ModelParcelLost(BaseModel, frozen=True):",
        "class ModelParcelLost[T](BaseModel):",
    ],
)
def test_an_end_with_more_at_its_head_is_refused(new: str) -> None:
    old = "class ModelParcelLost(BaseModel):"
    assert _MODELS.count(old) == 1
    result = _write(_MODELS.replace(old, new))
    assert result.swift_source == ""
    assert [refusal.method for refusal in result.refusals] == ["ModelParcelLost"]


def test_three_ends_keep_their_order() -> None:
    third = _LOST.replace("ModelParcelLost", "ModelParcelBurnt").replace(
        "not_found", "burnt"
    )
    end = _END.replace(
        "ModelParcelMoved | ModelParcelLost",
        "ModelParcelLost | ModelParcelBurnt | ModelParcelMoved",
    )
    swift = _write(_HEAD + _MOVED + _LOST + third + end).swift_source
    assert (
        "    case notFound(ModelParcelLost)\n"
        "    case burnt(ModelParcelBurnt)\n"
        "    case moved(ModelParcelMoved)\n"
    ) in swift


def test_an_end_without_a_further_field_is_refused() -> None:
    refusal = _write(_MODELS.replace("    reason: str\n", "")).refusals[0]
    assert (refusal.method, refusal.reason) == (
        "ModelParcelLost",
        "a record holds only typed fields",
    )


def test_a_closed_record_that_is_no_end_is_refused() -> None:
    assert _write(_HEAD + _MOVED + _LOST).refusals == (
        ModelFrameRefusal(method="ModelParcelMoved", reason=types._MEMBER_ALONE),
    )


@pytest.mark.parametrize("name", ["ModelParcelEnd", "ModelParcelLost"])
def test_neither_a_union_nor_an_end_stands_inside_a_record(name: str) -> None:
    refusal = _write(
        _MODELS + f"\n\nclass ModelBox(BaseModel):\n    inside: {name}\n"
    ).refusals[0]
    assert (refusal.method, refusal.parameter, refusal.reason) == (
        "ModelBox",
        "inside",
        "a type the tables do not know",
    )


@pytest.mark.parametrize("name", ["NonEmptyText", "DecodingError"])
def test_a_name_the_new_text_needs_is_taken(name: str) -> None:
    assert _write(_HEAD + f"class {name}(BaseModel):\n    a: str\n").refusals == (
        ModelFrameRefusal(method=name, reason="a reserved name"),
    )


@pytest.mark.parametrize("name", ["ModelParcelMoved", "ModelParcelEnd"])
def test_a_second_class_of_one_name_is_refused(name: str) -> None:
    assert _write(_MODELS + f"\n\nclass {name}(BaseModel):\n    a: str\n").refusals == (
        ModelFrameRefusal(method=name, reason="a reserved name"),
    )


_CONTRACT = """name: move_parcel_effect
contract_version:
  major: 2
  minor: 1
  patch: 0
node_type: effect
handler_routing:
  routing_strategy: operation_match
  handlers:
  - operation: move_parcel
    input_model: m.ModelMove
    output_model: m.ModelParcelEnd
event_bus:
  subscribe_topics:
  - onex.cmd.sample.move-parcel.v1
  publish_topics:
  - onex.evt.sample.parcel-moved.v1
terminal_event: onex.evt.sample.parcel-moved.v1
"""
_ALL = _MODELS + "\n\nclass ModelMove(BaseModel):\n    parcel_id: str\n"


def _protocol(
    models: str = _ALL, contract: str = _CONTRACT
) -> ModelNodeFrameSwiftProtocolResult:
    return FRAME_SWIFT_PROTOCOL.handle(
        ModelNodeFrameSwiftProtocolRequest(
            contract_source=contract, models_source=models, models_module="m"
        )
    )


def test_form_of_a_union_in_the_manifest_alone() -> None:
    contract = ModelSwiftContract.model_validate_json(
        json.dumps(
            {
                key: value
                for key, value in yaml.safe_load(_CONTRACT).items()
                if key in ModelSwiftContract.model_fields
            }
        )
    )
    manifest = written.wire_manifest(
        contract,
        (
            ModelFrameRecord(
                name="ModelMove", fields=(_field("shelf", "EnumShelf | None"),)
            ),
            ModelFrameRecord(name="ModelShop", fields=(_field("open", "bool"),)),
        ),
        (ModelFrameEnum(name="EnumShelf", members=(("TOP", "top"), ("LOW", "low"))),),
        (
            ModelSwiftUnion(
                name="ModelParcelEnd",
                tag="outcome",
                members=(
                    _member("moved", "A", _field("where", "ModelShop | None", "None")),
                    _member("lost", "B", _field("shelf", "EnumShelf")),
                ),
            ),
        ),
    )
    found = json.loads(manifest)
    assert found["input"] == {"shelf": [["low", "top"], "nullable"]}
    assert found["output"] == {
        "by": "outcome",
        "of": {
            "moved": {"where": [{"open": ["bool", "required"]}, "optional"]},
            "lost": {"shelf": [["low", "top"], "required"]},
        },
    }
    assert manifest == json.dumps(found, sort_keys=True, separators=(",", ":"))


def test_mark_of_a_union_holds_its_tag_its_words_and_every_end() -> None:
    result = _protocol()
    assert result.refusals == ()
    assert json.loads(result.wire_manifest)["output"] == {
        "by": "outcome",
        "of": {
            "moved": {
                "place": [_TEXT, "required"],
                "note": [_TEXT, "nullable"],
                "seen_by": ["str", "optional"],
            },
            "not_found": {"reason": ["str", "required"]},
        },
    }
    assert "async -> ModelParcelEnd\n" in result.protocol_source


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ('"not_found"', '"gone"'),
        ("outcome", "ending"),
        ("    reason: str\n", "    cause: str\n"),
        ("    reason: str\n", f"    reason: {_TEXT}\n"),
        ("    reason: str\n", "    reason: str\n    where: str\n"),
        (f"    place: {_TEXT}\n", "    place: str\n"),
        ("    seen_by: str | None = None\n", "    seen_by: str | None\n"),
    ],
)
def test_mark_of_another_union_is_another(old: str, new: str) -> None:
    assert old in _ALL
    changed = _protocol(_ALL.replace(old, new))
    assert changed.refusals == ()
    assert changed.shape != _protocol().shape


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("ModelParcelLost", "ModelParcelGone"),
        ("ModelParcelMoved | ModelParcelLost", "ModelParcelLost | ModelParcelMoved"),
        ("Nobody has it.", "Gone."),
        pytest.param(_MOVED + _LOST, _LOST + _MOVED, id="order of classes"),
    ],
)
def test_mark_stays_when_the_other_side_sees_no_difference(old: str, new: str) -> None:
    assert old in _ALL
    changed = _protocol(_ALL.replace(old, new))
    assert changed.refusals == ()
    assert changed.shape == _protocol().shape


def test_mark_of_a_record_with_the_keys_of_a_union_is_another() -> None:
    record = _HEAD + "class ModelParcelEnd(BaseModel):\n    by: str\n    of: str\n"
    result = _protocol(record + "\n\nclass ModelMove(BaseModel):\n    parcel_id: str\n")
    assert json.loads(result.wire_manifest)["output"] == {
        "by": ["str", "required"],
        "of": ["str", "required"],
    }


@pytest.mark.parametrize("side", ["ModelMove", "ModelParcelEnd"])
def test_an_end_alone_is_no_model_of_an_operation(side: str) -> None:
    result = _protocol(contract=_CONTRACT.replace(f"m.{side}", "m.ModelParcelLost"))
    assert [refusal.reason for refusal in result.refusals] == [
        "a model that is not a record of the given module"
    ]


def test_an_end_with_a_name_of_the_protocol_is_refused() -> None:
    result = _protocol(_ALL.replace("ModelParcelLost", "MoveParcelEffectV2Lost"))
    assert result.refusals == (
        ModelFrameRefusal(
            method="MoveParcelEffectV2Lost",
            reason="a name the written protocol needs itself",
        ),
    )
