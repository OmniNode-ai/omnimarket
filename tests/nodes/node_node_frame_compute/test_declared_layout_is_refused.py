# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A wrong layout is refused by name and writes no file (OMN-28771)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from pydantic import ValidationError

from tests.nodes.node_node_frame_compute.layout_support import (
    HANDLER_CLASS,
    NODE,
    digest_of,
    kept_request,
    lamp_request,
    lay_out,
    lay_out_declared,
)

_ENUM_MODULE = "omnimarket.enums.enum_projection_noop_reason"
_STAGE = "EnumRequestNoopStage"
_REASON = "EnumProjectionNoopReason"
_FACTS = "ModelRequestNoopFacts"
_FIELDS = "ModelRequestNoopFields"
_PROTOCOL = "ProtocolProjectionRequestNoop"
_SHARED = "src/omnimarket/models/model_other.py"

Change = Callable[[dict[str, Any]], object]


def _names(request: dict[str, Any]) -> list[str]:
    names: list[str] = request["types_files"][0]["names"]
    return names


def _second_file(request: dict[str, Any], *names: str, path: str = _SHARED) -> None:
    for name in names:
        if name in _names(request):
            _names(request).remove(name)
    request["types_files"].append(
        {"path": path, "docstring": "More.", "names": list(names)}
    )


def _place(path: str) -> Change:
    return lambda r: r["types_files"][0].update(path=path)


def _protocol(**values: object) -> Change:
    return lambda r: r["protocol_files"][0].update(values)


def _alias(**values: object) -> Change:
    return lambda r: r["aliases"][0].update(values)


def _existing(name: str, module: str = _ENUM_MODULE) -> Change:
    return lambda r: r["existing"].append({"name": name, "module": module})


def _drop_existing(name: str) -> Change:
    return lambda r: r.update(existing=[e for e in r["existing"] if e["name"] != name])


def _cycle(r: dict[str, Any]) -> None:
    # Failure holds the stage and Answer holds the fields: each file needs the other.
    _second_file(r, _STAGE, "ModelRequestNoopAnswer")


def _second_body(r: dict[str, Any]) -> None:
    r["body_digests"].append(dict(r["body_digests"][0]))


def _no_body(r: dict[str, Any]) -> None:
    r["frame"]["bodies"] = []
    r["body_digests"] = []


def _body_of_another(r: dict[str, Any]) -> None:
    r["frame"]["bodies"][0]["source"] += "\n\ndef other() -> None:\n    return None\n"


_SPARE = 'class EnumSpare(StrEnum):\n    ONE = "one"\n\n\n'
_PASTED = "X\nimport os"


def _unused_existing(r: dict[str, Any]) -> None:
    source = r["frame"]["protocol_source"]
    marker = "class RequestNoop(Protocol):"
    r["frame"]["protocol_source"] = source.replace(marker, _SPARE + marker)
    r["existing"].append({"name": "EnumSpare", "module": _ENUM_MODULE})


def _pasted_constant(r: dict[str, Any]) -> None:
    r["aliases"][0]["constant"] = _PASTED
    r["existing"][1]["name"] = _PASTED


# label -> (what is wrong, one of these names must stand in the refusal)
_WRONG: dict[str, tuple[Change, tuple[str, ...]]] = {
    "shared enum without a place": (lambda r: _names(r).remove(_STAGE), (_STAGE,)),
    "record without a place": (lambda r: _names(r).remove(_FACTS), (_FACTS,)),
    "existing enum not declared": (_drop_existing(_REASON), (_REASON,)),
    "record twice in one file": (lambda r: _names(r).append(_FACTS), (_FACTS,)),
    "record in two files": (
        lambda r: r["types_files"].append(
            {"path": _SHARED, "docstring": "More.", "names": [_FACTS]}
        ),
        (_FACTS,),
    ),
    "enum both written and existing": (lambda r: _names(r).append(_REASON), (_REASON,)),
    "a name that is no type": (
        lambda r: _names(r).append("ModelGhost"),
        ("ModelGhost",),
    ),
    "an unexpected existing name": (_existing("GHOST"), ("GHOST",)),
    "an existing name no file uses": (_unused_existing, ("EnumSpare",)),
    "an existing name that takes over an import": (
        _existing("BaseModel", "elsewhere"),
        ("BaseModel",),
    ),
    "pasted source as a constant": (_pasted_constant, (_PASTED,)),
    "an existing name twice": (_existing(_REASON), (_REASON,)),
    "an existing record": (_existing(_FACTS), (_FACTS,)),
    "pasted source as a module": (
        lambda r: r["existing"][0].update(module="os\nimport sys"),
        (_REASON,),
    ),
    "protocol of another owner": (
        _protocol(handler_class="HandlerOther"),
        (_PROTOCOL,),
    ),
    "protocol named like a type": (_protocol(name=_FACTS), (_FACTS,)),
    "protocol name holding source": (
        _protocol(name="X:\n    pass\nimport os"),
        ("X:\n    pass\nimport os",),
    ),
    "source pasted in a docstring": (
        _protocol(docstring='x"""\nimport os\n"""'),
        ("src/omnimarket/protocols/protocol_projection_request_noop.py",),
    ),
    "source pasted in a class docstring": (
        _protocol(class_docstring='x"""\n    import os\n    """'),
        (_PROTOCOL,),
    ),
    "handler export left out": (
        lambda r: r.update(handler_exports=[]),
        ("handler_exports",),
    ),
    "another export": (
        lambda r: r["handler_exports"].append("HandlerOther"),
        ("handler_exports",),
    ),
    "alias left out": (lambda r: r.update(aliases=[]), ("NOOP_REASON_KEY",)),
    "alias import left out": (_drop_existing("NOOP_REASON_KEY"), ("NOOP_REASON_KEY",)),
    "alias of no record": (_alias(record="ModelGhost"), ("ModelGhost",)),
    "alias of no field": (_alias(field="ghost"), ("ghost",)),
    "field aliased twice": (
        lambda r: r["aliases"].append(dict(r["aliases"][0])),
        ("reason",),
    ),
    "outside the package": (
        _place("src/elsewhere/model_x.py"),
        ("src/elsewhere/model_x.py",),
    ),
    "outside the source root": (_place("docs/model_x.py"), ("docs/model_x.py",)),
    "a parent step": (_place("src/omnimarket/../x.py"), ("src/omnimarket/../x.py",)),
    "an absolute place": (_place("/src/omnimarket/x.py"), ("/src/omnimarket/x.py",)),
    "a backslash": (
        _place("src/omnimarket\\models\\x.py"),
        ("src/omnimarket\\models\\x.py",),
    ),
    "not a module": (
        _place("src/omnimarket/models/x.yaml"),
        ("src/omnimarket/models/x.yaml",),
    ),
    "an existing package file": (
        _place("src/omnimarket/models/__init__.py"),
        ("src/omnimarket/models/__init__.py",),
    ),
    "inside the written node": (
        _place(f"src/omnimarket/nodes/{NODE}/handlers/__init__x.py"),
        (f"src/omnimarket/nodes/{NODE}/handlers/__init__x.py",),
    ),
    "one path for two files": (
        _protocol(path="src/omnimarket/models/model_projection_request_noop.py"),
        ("src/omnimarket/models/model_projection_request_noop.py",),
    ),
    "a type before what it holds": (
        lambda r: _names(r).reverse(),
        (
            "ModelProjectionRequestNoopComputeResult",
            "ModelProjectionRequestNoopComputeRequest",
            "ModelRequestNoopAnswer",
            "ModelRequestNoopFailure",
            _FIELDS,
        ),
    ),
    "files that need each other": (_cycle, ("types_files", _SHARED)),
    "another digest": (
        lambda r: r["body_digests"][0].update(sha256=digest_of("other")),
        ("request_noop",),
    ),
    "body changed under its digest": (_body_of_another, ("request_noop",)),
    "digest left out": (lambda r: r.update(body_digests=[]), ("request_noop",)),
    "digest twice": (_second_body, ("request_noop",)),
    "digest of no body": (
        lambda r: r["body_digests"].append({"name": "ghost", "sha256": "0" * 64}),
        ("ghost",),
    ),
    "no body at all": (_no_body, ("request_noop",)),
    "a frame the node refuses": (
        lambda r: r["frame"].update(protocol_name="Missing"),
        ("RequestNoop", "Missing"),
    ),
}


def test_declared_layout_is_refused_only_when_something_is_wrong() -> None:
    result = lay_out(kept_request())

    assert result.refusals == ()
    assert len(result.files) == 7
    assert result.handler_path.endswith(".py")
    assert HANDLER_CLASS in result.files[3].content


@pytest.mark.parametrize("label", list(_WRONG))
def test_declared_layout_is_refused_by_name_and_writes_no_file(label: str) -> None:
    change, offenders = _WRONG[label]
    request = kept_request()
    change(request)

    result = lay_out(request)

    assert result.files == ()
    assert result.complete_files == ()
    assert result.handler_path == ""
    assert result.refusals, label
    refusal = result.refusals[0]
    assert refusal.reason
    assert {refusal.method, refusal.parameter} & set(offenders), refusal


_UNDECLARED: dict[str, tuple[Change, str]] = {
    "finished files": (
        lambda r: r.update(files=[{"relative_path": "x", "content": "y"}]),
        "files",
    ),
    "a plugin edit": (lambda r: r.update(plugin={"source": "class P: ..."}), "plugin"),
    "a replacement string": (
        lambda r: r["types_files"][0].update(replacements={"a": "b"}),
        "replacements",
    ),
    "free source for a file": (
        lambda r: r["protocol_files"][0].update(source="import os"),
        "source",
    ),
    "a document fact left out": (
        lambda r: r["documents"]["contract"].pop("operation"),
        "operation",
    ),
    "documents left unsaid": (lambda r: r.pop("documents"), "documents"),
    "exports left unsaid": (lambda r: r.pop("handler_exports"), "handler_exports"),
    "no types file": (lambda r: r.update(types_files=[]), "types_files"),
    "no protocol owner": (lambda r: r.update(protocol_files=[]), "protocol_files"),
    "no adapter reference": (lambda r: r.pop("adapter_reference"), "adapter_reference"),
    "no entry names": (lambda r: r.update(entry_names=[]), "entry_names"),
}


@pytest.mark.parametrize("label", list(_UNDECLARED))
def test_declared_layout_is_refused_by_the_request_model(label: str) -> None:
    change, field = _UNDECLARED[label]
    request = kept_request()
    change(request)

    with pytest.raises(ValidationError) as raised:
        lay_out(request)

    assert field in str(raised.value)


# too short to hold src, the package and a file
@pytest.mark.parametrize(
    "path", ["src", "", "src/", "src/omnimarket", "src/model_lamp.py"]
)
def test_declared_layout_is_refused_when_a_place_has_too_few_parts(path: str) -> None:
    request = lamp_request()
    request["types_files"][0]["path"] = path

    result = lay_out_declared(request)

    assert result.files == ()
    assert result.complete_files == ()
    assert [(item.reason, item.parameter) for item in result.refusals] == [
        ("path is not a normalized relative POSIX path", path)
    ]


# The class or function that registers the handler is one ASCII Python identifier after one colon.
_REFUSED_REFERENCES = {
    "empty": "",
    "no colon": "omnimarket.lamp",
    "no module": ":register_lamp",
    "no name": "omnimarket.lamp:",
    "two colons": "omnimarket.lamp:PluginLamp:register_lamp",
    "a doubled colon": "omnimarket.lamp::register_lamp",
    "a dotted name": "omnimarket.lamp:PluginLamp.register",
    "a space inside": "omnimarket.lamp:register lamp",
    "a space before": "omnimarket.lamp: register_lamp",
    "a space after": "omnimarket.lamp:register_lamp ",
    "a call": "omnimarket.lamp:register_lamp()",
    "a path": "src/omnimarket/lamp.py:register_lamp",
    "a path after the colon": "omnimarket.lamp:lamp/register",
    "a digit first": "omnimarket.lamp:1register",
    "a capital in the module": "omnimarket.Lamp:register_lamp",
    "the keyword lambda": "omnimarket.lamp:lambda",
    "the keyword class": "omnimarket.lamp:class",
    "the keyword None": "omnimarket.lamp:None",
    "a letter outside ASCII": "omnimarket.lamp:registr\u00e9",
    "a trailing line break": "omnimarket.lamp:register_lamp\n",
    "a trailing carriage return": "omnimarket.lamp:register_lamp\r",
}


@pytest.mark.parametrize("label", list(_REFUSED_REFERENCES))
def test_declared_layout_is_refused_for_a_reference_that_names_nothing(
    label: str,
) -> None:
    request = kept_request()
    request["adapter_reference"] = _REFUSED_REFERENCES[label]

    with pytest.raises(ValidationError) as raised:
        lay_out(request)

    assert [error["loc"] for error in raised.value.errors()] == [("adapter_reference",)]
