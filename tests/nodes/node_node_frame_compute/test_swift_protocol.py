# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A contract written as a Swift protocol with its shape mark and descriptor (OMN-28867)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_node_frame_compute.container.container_frame_swift import (
    FRAME_SWIFT,
)
from omnimarket.nodes.node_node_frame_compute.container.container_frame_swift_protocol import (
    FRAME_SWIFT_PROTOCOL,
)
from omnimarket.nodes.node_node_frame_compute.handlers import (
    handler_node_frame_swift_protocol as written,
)
from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_swift import (
    ModelNodeFrameSwiftRequest,
)
from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_swift_protocol import (
    ModelNodeFrameSwiftProtocolRequest,
    ModelNodeFrameSwiftProtocolResult,
)

pytestmark = pytest.mark.unit

_CONTRACT = """name: move_parcel_effect
contract_version:
  major: 2
  minor: 1
  patch: 0
node_type: effect
description: Move one parcel.
handler_routing:
  routing_strategy: operation_match
  handlers:
  - operation: move_parcel
    input_model: move_parcel_effect.models.ModelMove
    output_model: move_parcel_effect.models.ModelMoved
event_bus:
  subscribe_topics:
  - onex.cmd.sample.move-parcel.v1
  publish_topics:
  - onex.evt.sample.parcel-moved.v1
terminal_event: onex.evt.sample.parcel-moved.v1
"""
_MODELS = '''from enum import StrEnum

from pydantic import BaseModel


class EnumShelf(StrEnum):
    """Where it goes."""

    TOP = "top"
    LOW = "low"


class ModelMove(BaseModel):
    """One move."""

    parcel_id: str
    shelf: EnumShelf | None
    note: str | None = None


class ModelMoved(BaseModel):
    """Its end."""

    moved: bool
'''
_MANIFEST = (
    '{"command_topic":"onex.cmd.sample.move-parcel.v1",'
    '"input":{"note":["str","optional"],"parcel_id":["str","required"],"shelf":[["low","top"],"nullable"]},'
    '"major":2,"name":"move_parcel_effect","operation":"move_parcel",'
    '"output":{"moved":["bool","required"]},"terminal_event":"onex.evt.sample.parcel-moved.v1"}'
)
_SHAPE = hashlib.sha256(_MANIFEST.encode()).hexdigest()
_MARK = f"MoveParcelEffectV2Shape_{_SHAPE[:12]}"
_SWIFT = f"""// SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
// SPDX-License-Identifier: MIT
// Written from the contract. Do not edit.

/// The form this contract had when the protocol was written. Another form has another name.
public enum {_MARK} {{}}

public protocol MoveParcelEffectV2: Sendable {{
    /// Written by hand in the handler's own file: static let builtFor = {_MARK}.self
    static var builtFor: {_MARK}.Type {{ get }}

    func handle(_ input: ModelMove) async -> ModelMoved
}}

public enum MoveParcelEffectV2Descriptor {{
    public static let name = "move_parcel_effect"
    public static let major = 2
    public static let nodeType = "effect"
    public static let operation = "move_parcel"
    public static let commandTopic = "onex.cmd.sample.move-parcel.v1"
    public static let terminalEvent = "onex.evt.sample.parcel-moved.v1"
    public static let shape = "{_SHAPE}"
}}
"""


def _write(
    contract: str = _CONTRACT,
    models: str = _MODELS,
    module: str = "move_parcel_effect.models",
) -> ModelNodeFrameSwiftProtocolResult:
    return FRAME_SWIFT_PROTOCOL.handle(
        ModelNodeFrameSwiftProtocolRequest(
            contract_source=contract, models_source=models, models_module=module
        )
    )


def test_a_contract_gives_its_protocol_and_the_same_request_the_same_text() -> None:
    first, second = _write(), _write()
    assert first.refusals == ()
    assert first.wire_manifest == _MANIFEST
    assert first.shape == _SHAPE
    assert first.protocol_source == _SWIFT
    assert first.not_carried == ("description",)
    assert second == first


def test_the_types_are_the_ones_the_printer_of_types_writes() -> None:
    types = FRAME_SWIFT.handle(ModelNodeFrameSwiftRequest(models_source=_MODELS))
    assert _write().types_source == types.swift_source
    assert [record.name for record in types.records] == ["ModelMove", "ModelMoved"]
    assert [enum.name for enum in types.enums] == ["EnumShelf"]


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("    parcel_id: str\n", "    parcel_id: str\n    weight: int\n"),
        ("    parcel_id: str\n", "    parcel_id: int\n"),
        ("    parcel_id: str\n", "    parcel_id: str | None\n"),
        ("    shelf: EnumShelf | None\n", "    shelf: EnumShelf | None = None\n"),
        ("    note: str | None = None\n", "    note: str | None\n"),
        ("    note: str | None = None\n", "    notes: str | None = None\n"),
        ('    LOW = "low"\n', '    LOW = "lower"\n'),
        ('    LOW = "low"\n', ""),
    ],
)
def test_another_form_of_a_model_has_another_mark(old: str, new: str) -> None:
    assert _MODELS.count(old) == 1
    changed = _write(models=_MODELS.replace(old, new))
    assert changed.refusals == ()
    assert changed.shape != _SHAPE
    assert _MARK not in changed.protocol_source


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("operation: move_parcel\n", "operation: carry_parcel\n"),
        ("move-parcel.v1", "move-parcel.v2"),
        ("parcel-moved.v1", "parcel-moved.v2"),
        ("major: 2", "major: 3"),
        ("name: move_parcel_effect", "name: carry_parcel_effect"),
        ("models.ModelMoved", "models.ModelMove"),
        ("models.ModelMove\n", "models.ModelMoved\n"),
    ],
)
def test_another_form_of_the_contract_has_another_mark(old: str, new: str) -> None:
    assert old in _CONTRACT
    changed = _write(contract=_CONTRACT.replace(old, new))
    assert changed.refusals == ()
    assert changed.shape != _SHAPE


_UNUSED = """

class EnumUnused(StrEnum):
    ONE = "one"


class ModelUnused(BaseModel):
    what: EnumUnused
"""


@pytest.mark.parametrize(
    ("contract", "models"),
    [
        (_CONTRACT.replace("Move one parcel.", "Carry it."), _MODELS),
        (_CONTRACT.replace("minor: 1", "minor: 9"), _MODELS),
        (_CONTRACT + "metadata:\n  tags: []\n", _MODELS),
        (_CONTRACT, _MODELS.replace("One move.", "Another word.")),
        (_CONTRACT, _MODELS.replace("TOP =", "HIGH =")),
        pytest.param(_CONTRACT, _MODELS + _UNUSED, id="unused types"),
        (_CONTRACT, _MODELS.replace("EnumShelf", "EnumBoard")),
        (
            _CONTRACT.replace("models.ModelMove\n", "models.ModelCarry\n"),
            _MODELS.replace("ModelMove(", "ModelCarry("),
        ),
        (
            _CONTRACT,
            _MODELS.replace(
                "    parcel_id: str\n    shelf: EnumShelf | None\n",
                "    shelf: EnumShelf | None\n    parcel_id: str\n",
            ),
        ),
    ],
)
def test_what_another_side_cannot_see_keeps_the_mark(
    contract: str, models: str
) -> None:
    assert (contract, models) != (_CONTRACT, _MODELS)
    result = _write(contract=contract, models=models)
    assert result.refusals == ()
    assert result.shape == _SHAPE


_SECOND = """  - operation: other
    input_model: move_parcel_effect.models.ModelMove
    output_model: move_parcel_effect.models.ModelMoved
"""


@pytest.mark.parametrize(
    ("old", "new", "method", "parameter", "reason"),
    [
        ("node_type: effect", "node_type: compute", "", "node_type", written._KIND),
        (
            "event_bus:\n",
            _SECOND + "event_bus:\n",
            "",
            "handler_routing",
            written._ONE_OPERATION,
        ),
        (
            "  - onex.cmd.sample.move-parcel.v1\n",
            "  - onex.cmd.sample.move-parcel.v1\n  - onex.cmd.sample.other.v1\n",
            "",
            "subscribe_topics",
            written._ONE_COMMAND,
        ),
        (
            "  subscribe_topics:\n  - onex.cmd.sample.move-parcel.v1\n",
            "  subscribe_topics: []\n",
            "",
            "subscribe_topics",
            written._ONE_COMMAND,
        ),
        (
            "  - onex.evt.sample.parcel-moved.v1\n",
            "  - onex.evt.sample.parcel-moved.v1\n  - onex.evt.sample.other.v1\n",
            "",
            "publish_topics",
            written._ONE_END,
        ),
        (
            "terminal_event: onex.evt.sample.parcel-moved.v1",
            "terminal_event: onex.evt.sample.other.v1",
            "",
            "publish_topics",
            written._ONE_END,
        ),
        (
            "models.ModelMove\n",
            "models.ModelMissing\n",
            "move_parcel",
            "input_model",
            written._NOT_A_RECORD,
        ),
        (
            "models.ModelMove\n",
            "other.ModelMove\n",
            "move_parcel",
            "input_model",
            written._NOT_A_RECORD,
        ),
        (
            "models.ModelMoved",
            "models.EnumShelf",
            "move_parcel",
            "output_model",
            written._NOT_A_RECORD,
        ),
        (
            "name: move_parcel_effect",
            "name: move-parcel",
            "",
            "name",
            written._NAME_FORM,
        ),
    ],
)
def test_a_contract_without_a_swift_form_is_refused_by_name(
    old: str, new: str, method: str, parameter: str, reason: str
) -> None:
    assert _CONTRACT.count(old) >= 1
    result = _write(contract=_CONTRACT.replace(old, new, 1))
    assert (result.types_source, result.protocol_source, result.shape) == ("", "", "")
    assert [(r.method, r.parameter, r.reason) for r in result.refusals] == [
        (method, parameter, reason)
    ]


def test_the_first_reason_of_several_is_given() -> None:
    worse = _CONTRACT.replace("node_type: effect", "node_type: reducer").replace(
        "models.Model", "other.Model"
    )
    assert _write(contract=worse).refusals[0].parameter == "node_type"
    both = _CONTRACT.replace("models.Model", "other.Model")
    assert _write(contract=both).refusals[0].parameter == "input_model"


@pytest.mark.parametrize(
    ("contract", "parameter", "reason"),
    [
        ("a: [\n", "", "the contract does not parse: "),
        ("a: 2020-13-45\n", "", "the contract does not parse: "),
        ("a: !!bool maybe\n", "", "the contract does not parse: "),
        ('a: !!int ""\n', "", "the contract does not parse: "),
        ("a: !!timestamp x\n", "", "the contract does not parse: "),
        ("a: !!timestamp {=: !!bool }\n", "", "the contract does not parse: "),
        pytest.param(
            "a: " + "1:" + ":".join(["59"] * 200) + ".5\n",
            "",
            "the contract does not parse: ",
            id="a number beyond its range",
        ),
        pytest.param(
            "a: " + "9" * 5000 + "\n",
            "",
            "the contract does not parse: ",
            id="a number too long to read",
        ),
        pytest.param(
            "a: " + "[" * 3000 + "]" * 3000 + "\n",
            "",
            "the contract does not parse: ",
            id="lists nested too deep",
        ),
        (
            _CONTRACT.replace("terminal_event: ", "terminal_event: &end [*end]  # "),
            "",
            written._NOT_JSON,
        ),
        (
            _CONTRACT.replace("major: 2", f"major: {2**63}"),
            "contract_version.major",
            "Input should be less than or equal to 9223372036854775807",
        ),
        ("- a\n", "", written._NOT_A_MAPPING),
        ("1: a\n", "", written._NOT_A_MAPPING),
        (
            _CONTRACT.replace("name: move_parcel_effect", "name: 2027-01-01"),
            "",
            written._NOT_JSON,
        ),
        (
            _CONTRACT.replace("major: 2", "major: true"),
            "contract_version.major",
            "Input should be a valid integer",
        ),
        (
            _CONTRACT.replace("terminal_event:", "last_event:"),
            "terminal_event",
            "Field required",
        ),
        (
            _CONTRACT.replace(
                "    output_model: move_parcel_effect.models.ModelMoved\n", ""
            ),
            "handler_routing.handlers.0.output_model",
            "Field required",
        ),
    ],
)
def test_a_contract_that_cannot_be_read_says_where(
    contract: str, parameter: str, reason: str
) -> None:
    result = _write(contract=contract)
    (refusal,) = result.refusals
    assert refusal.parameter == parameter
    assert refusal.reason.startswith(reason)
    assert result.protocol_source == ""


def test_a_refusal_of_the_models_is_passed_on() -> None:
    (refusal,) = _write(models=_MODELS + "    at: float\n").refusals
    assert (refusal.method, refusal.parameter) == ("ModelMoved", "at")


@pytest.mark.parametrize("name", ["MoveParcelEffectV2", "MoveParcelEffectV2Descriptor"])
@pytest.mark.parametrize(
    "body", ["(BaseModel):\n    a: str\n", '(StrEnum):\n    A = "a"\n']
)
def test_a_model_with_a_name_of_the_protocol_is_refused(name: str, body: str) -> None:
    (refusal,) = _write(models=f"{_MODELS}\n\nclass {name}{body}").refusals
    assert (refusal.method, refusal.reason) == (name, written._TAKEN)


def test_a_record_inside_a_record_is_written_out_where_it_stands() -> None:
    inner = (
        "class ModelInner(BaseModel):\n    shelf: EnumShelf\n    size: int | None\n\n\n"
    )
    models = _MODELS.replace("class ModelMove(", inner + "class ModelMove(").replace(
        "    parcel_id: str\n",
        "    parcel_id: str\n    one: ModelInner\n    two: ModelInner | None = None\n",
    )
    form = {"shelf": [["low", "top"], "required"], "size": ["int", "nullable"]}
    sent = json.loads(_write(models=models).wire_manifest)["input"]
    assert (sent["one"], sent["two"]) == ([form, "required"], [form, "optional"])
    assert "Inner" not in _write(models=models).wire_manifest


def test_a_text_with_half_a_character_is_refused() -> None:
    models = _MODELS.replace('LOW = "low"', 'LOW = "\\ud800"')
    (refusal,) = _write(models=models).refusals
    assert refusal.method == "EnumShelf"
    topic = _CONTRACT.replace("operation: move_parcel", 'operation: "\\ud800"')
    assert _write(contract=topic).protocol_source == ""


@pytest.mark.parametrize(
    ("name", "major", "stem"),
    [
        ("send_question_effect", 1, "SendQuestionEffectV1"),
        ("a", 0, "AV0"),
        ("step_2_go", 12, "Step2GoV12"),
        ("Send", 1, None),
        ("send__question", 1, None),
        ("_send", 1, None),
        ("send_", 1, None),
        ("2_send", 1, None),
        ("send question", 1, None),
        ("send\n", 1, None),
        ("", 1, None),
    ],
)
def test_a_contract_name_has_one_beginning_or_none(
    name: str, major: int, stem: str | None
) -> None:
    assert written.swift_stem(name, major) == stem


def test_texts_of_the_contract_are_written_as_swift_reads_them() -> None:
    odd = _CONTRACT.replace("operation: move_parcel", "operation: 'a \"b\" \\(c)'")
    result = _write(contract=odd)
    assert (
        'public static let operation = "a \\"b\\" \\\\(c)"\n' in result.protocol_source
    )
    assert json.loads(result.wire_manifest)["operation"] == 'a "b" \\(c)'


def test_topics_are_written_as_swift_reads_them() -> None:
    odd = _CONTRACT.replace(
        "onex.cmd.sample.move-parcel.v1", "'c \"1\" \\(x)'"
    ).replace("onex.evt.sample.parcel-moved.v1", "'e \"2\" \\(y)'")
    text = _write(contract=odd).protocol_source
    assert 'public static let commandTopic = "c \\"1\\" \\\\(x)"\n' in text
    assert 'public static let terminalEvent = "e \\"2\\" \\\\(y)"\n' in text


def test_the_contract_names_the_handler_that_writes_the_protocol() -> None:
    contract = Path(written.__file__).parents[1] / "contract.yaml"
    declared = yaml.safe_load(contract.read_text())["in_process_handlers"]
    handler = type(FRAME_SWIFT_PROTOCOL)
    assert declared["frame_swift_protocol"] == {
        "handler": {"module": handler.__module__, "class": handler.__name__}
    }
