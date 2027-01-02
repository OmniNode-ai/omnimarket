# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28736: the handler that cuts sent keys, reached as its contract names it.

Its request holds keys. So the node must not be reachable from the bus, and neither the
request nor the result may show in a log, a text form or an error.
"""

from __future__ import annotations

import json
import logging
import time
from importlib import import_module
from importlib.resources import files
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from omnimarket.handlers.handler_sent_key_removal import HandlerSentKeyRemoval
from omnimarket.models.delegation.model_sent_key_removal import (
    ModelSentKeyRemovalRequest,
)
from omnimarket.nodes.node_sent_key_removal_compute.container.container_sent_key_removal import (
    SENT_KEY_REMOVAL,
)
from omnimarket.nodes.node_sent_key_removal_compute.protocols.protocol_sent_key_removal import (
    ProtocolSentKeyRemoval,
)

pytestmark = pytest.mark.unit

NODE = "omnimarket.nodes.node_sent_key_removal_compute"
#: Made-up keys. The second one has a sign that JSON can write in another way.
KEY = "acme.customer.41f7c2d9e0"
KEY_WITH_SLASH = "acme/customer/41f7c2d9e0"
KEY_OF_DIGITS = "4071" * 4
KEY_OF_TWO_LINES = "acme\ncustomer.41f7c2d9e0"


def _contract() -> dict[str, Any]:
    text = files(NODE).joinpath("contract.yaml").read_text()
    contract = yaml.safe_load(text)
    assert isinstance(contract, dict)
    return contract


def _named(path: str) -> Any:
    module, name = path.rsplit(".", 1)
    return getattr(import_module(module), name)


def _through_the_contract(value: Any, *secrets: str) -> Any:
    declared = _contract()["handler"]
    handler = getattr(import_module(declared["module"]), declared["class"])()
    request = _named(declared["input_model"])(value=value, secrets=secrets)
    result = handler.handle(request)
    assert isinstance(result, _named(declared["output_model"]))
    return result.value


@pytest.mark.parametrize(
    ("said", "secrets", "left"),
    [
        (f"bad key {KEY}!", (KEY,), "bad key [redacted]!"),
        ("bad key acme...d9e0", (KEY,), "bad key [redacted]"),
        (r"bad acme\/customer\/41f7c2d9e0", (KEY_WITH_SLASH,), "bad [redacted]"),
        (r"bad acme\u002Fcustomer/41f7c2d9e0", (KEY_WITH_SLASH,), "bad [redacted]"),
        (r"bad acme\\\/customer\\\/41f7c2d9e0", (KEY_WITH_SLASH,), "bad [redacted]"),
        (
            {"error": {"code": int(KEY_OF_DIGITS), KEY: [KEY, 429, None, True]}},
            (KEY, KEY_OF_DIGITS),
            {
                "error": {
                    "code": "[redacted]",
                    "[redacted]": ["[redacted]", 429, None, True],
                }
            },
        ),
        (f"{KEY}-and-more", (KEY, f"{KEY}-and-more"), "[redacted]"),
        (f"bad key {KEY}", (f" {KEY}\n",), "bad key [redacted]"),
        (
            f"bad {f'Bearer {KEY_OF_TWO_LINES}'.encode()!r}",
            (KEY_OF_TWO_LINES,),
            "bad b'Bearer [redacted]'",
        ),
        (r"bad acme\u000acustomer.41f7c2d9e0", (KEY_OF_TWO_LINES,), "bad [redacted]"),
        (r"bad acme\x0bcustomer.41f7", ("acme\vcustomer.41f7",), "bad [redacted]"),
        (r"bad acme\u00fc.41f7c2d9e0", ("acme\u00fc.41f7c2d9e0",), "bad [redacted]"),
    ],
    ids=[
        "whole",
        "masked",
        "slash",
        "unicode",
        "twice",
        "body",
        "longer",
        "blanks",
        "two lines",
        "two lines unicode",
        "control",
        "umlaut",
    ],
)
def test_golden_the_key_is_cut_and_the_rest_stays(
    said: Any, secrets: tuple[str, ...], left: Any
) -> None:
    assert _through_the_contract(said, *secrets) == left


@pytest.mark.parametrize("secrets", [(), ("",), (" ",)], ids=["none", "empty", "blank"])
def test_nothing_is_cut_without_a_real_key(secrets: tuple[str, ...]) -> None:
    said = {"message": "the key is bad", "code": 1310, "param": None}

    assert repr(_through_the_contract(said, *secrets)) == repr(said)


@pytest.mark.parametrize(
    "wrong",
    [
        {"value": KEY},
        {"secrets": (KEY,)},
        {"value": KEY, "secrets": KEY},
        {"value": KEY, "secrets": (KEY,), "topic": KEY},
    ],
    ids=["no keys", "no answer", "one text", "one more field"],
)
def test_error_a_wrong_request_is_refused_and_the_error_shows_no_key(
    wrong: dict[str, Any],
) -> None:
    with pytest.raises(ValidationError) as refused:
        ModelSentKeyRemovalRequest(**wrong)

    assert KEY not in str(refused.value)
    assert KEY not in repr(refused.value)


@pytest.mark.parametrize("unicode", [False, True], ids=["short", "unicode"])
@pytest.mark.parametrize("times", [1, 2, 3])
def test_a_key_in_json_in_json_in_json_is_cut(times: int, unicode: bool) -> None:
    """Each time JSON is written into JSON, there are more backslashes before a sign."""
    key = r"""-acme/cust+omer"41\f7c2""" + "\nd9e0"
    said = f"bad key {key}!"
    if unicode:
        for sign in "/+":
            said = said.replace(sign, f"\\u{ord(sign):04x}")
        times -= 1
    for _ in range(times):
        said = json.dumps({"m": said}).replace("/", r"\/")

    left = _through_the_contract(said, key)
    assert "bad key [redacted]!" in left
    assert "acme" not in left
    assert "41" not in left
    assert "d9e0" not in left


@pytest.mark.parametrize("first", ["-", "\\"], ids=["dash", "backslash"])
def test_a_long_run_of_backslashes_is_not_slow(first: str) -> None:
    """The time of this process only, so that a busy computer does not break it."""
    said = "\\" * 160_000
    began = time.process_time()

    left = _through_the_contract(said, f"{first}acme.customer.41f7c2d9e0")
    assert left == said
    assert time.process_time() - began < 10


def test_nothing_on_the_bus_and_no_command_reaches_it() -> None:
    contract = _contract()

    assert contract["event_bus"] == {"subscribe_topics": [], "publish_topics": []}
    assert contract["metadata"]["transport_type"] == "local"
    assert contract["runtime_profiles"] == []
    assert contract["descriptor"]["runtime_profiles"] == []
    assert set(contract["runtime_dispatch"]) == {"external_trigger", "callers"}
    assert not {
        "handler_routing",
        "terminal_event",
        "published_events",
        "http_mount",
    } & set(contract)
    assert "onex.cmd." not in str(contract)
    assert "onex.evt." not in str(contract)


def test_the_request_and_the_result_are_never_logged_or_printed(
    caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    said = f"bad key {KEY}, other word"
    request = ModelSentKeyRemovalRequest(value=said, secrets=(KEY,))
    with caplog.at_level(logging.DEBUG):
        result = HandlerSentKeyRemoval().handle(request)

    assert result.value == "bad key [redacted], other word"
    assert caplog.records == []
    assert capsys.readouterr() == ("", "")
    for shown in (repr(request), str(request), repr(result), str(result)):
        assert KEY not in shown
        assert "other word" not in shown


def test_both_call_steps_get_the_handler_that_the_contract_names() -> None:
    declared = _contract()["handler"]

    assert isinstance(SENT_KEY_REMOVAL, ProtocolSentKeyRemoval)
    assert type(SENT_KEY_REMOVAL).__module__ == declared["module"]
    assert type(SENT_KEY_REMOVAL).__name__ == declared["class"]
