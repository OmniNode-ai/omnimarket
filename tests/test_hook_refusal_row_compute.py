# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The hook refusal row decision matches the recorder it replaces, case for case."""

import json
import re
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from omnimarket.models.error_normalizer import ModelErrorNormalizerFacts
from omnimarket.nodes.node_hook_refusal_row_compute.handlers import (
    HandlerHookRefusalRowCompute,
)
from omnimarket.nodes.node_hook_refusal_row_compute.handlers.handler_hook_refusal_row import (
    redact_detail,
)
from omnimarket.nodes.node_hook_refusal_row_compute.models import (
    ModelHookRefusalRowRequest,
)

pytestmark = pytest.mark.unit

FACTS = ModelErrorNormalizerFacts.model_validate(
    json.loads(
        (
            Path(__file__).parent
            / "unit/nodes/node_error_class_normalize_compute/fixtures/normalizer_facts.json"
        ).read_text()
    )
)

GOLDEN = json.loads(
    (Path(__file__).parent / "fixtures" / "hook_refusal_row_golden.json").read_text()
)
NODE = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "omnimarket"
    / "nodes"
    / "node_hook_refusal_row_compute"
)


def request(**updates: object) -> ModelHookRefusalRowRequest:
    base: dict[str, object] = {
        "normalizer_facts": FACTS,
        "guard": "pre_tool_use_worktree_guard.sh",
        "reason": "worktree outside the sanctioned root",
        "timestamp": "2026-10-09T06:00:00Z",
    }
    return ModelHookRefusalRowRequest(**(base | updates))


@pytest.mark.parametrize(
    "case",
    GOLDEN["cases"],
    ids=[f"case-{i}" for i in range(len(GOLDEN["cases"]))],
)
def test_matches_the_recorder_golden(case: dict[str, dict[str, object]]) -> None:
    """Every field but the detail matches the legacy recorder; the detail is whole.

    OMN-27212, RULING 2026-12-06T22:19:23Z: the recorder cut the detail at 240
    characters. The row decision does not cut it, but secret-shaped spans are
    redacted first (OMN-27481), so the golden's detail and the row's detail
    cell are the two things this test does not compare to the legacy oracle.
    """
    result = HandlerHookRefusalRowCompute().handle(
        ModelHookRefusalRowRequest(normalizer_facts=FACTS, **case["request"])
    )
    assert result.detail == redact_detail(case["request"].get("detail", ""))
    legacy = result.model_dump(
        exclude={"repeated_secret", "class_key", "key_version", "detail"}
    )
    legacy["row"] = result.row.replace(
        f"class_key={result.class_key} | key_version={result.key_version} | ", ""
    )
    expected = {k: v for k, v in case["expected"].items() if k != "detail"}
    cell = re.compile(r" \| detail=.*? \| existing=OMN-18946 \| ")
    legacy["row"] = cell.sub(" | existing=OMN-18946 | ", str(legacy["row"]))
    expected["row"] = cell.sub(" | existing=OMN-18946 | ", str(expected["row"]))
    assert legacy == expected
    assert result.class_key
    assert result.key_version
    assert result.repeated_secret == (result.guard == GOLDEN["secret_guard"])


def test_golden_covers_redaction_and_the_secret_session_key() -> None:
    cases = GOLDEN["cases"]
    assert len(cases) == 144
    assert any("[redacted]" in c["expected"]["row"] for c in cases), (
        "the legacy oracle redacted; the row decision redacts secret-shaped spans (OMN-27481)"
    )
    assert any(
        c["expected"]["guard"] == GOLDEN["secret_guard"] and c["request"]["session"]
        for c in cases
    )
    assert any(c["expected"]["guard"] == "unknown-guard" for c in cases)


def test_a_secret_guard_session_scopes_the_key_and_no_other_guard_does() -> None:
    handler = HandlerHookRefusalRowCompute()
    secret = GOLDEN["secret_guard"]
    one = handler.handle(request(guard=secret, session="a"))
    two = handler.handle(request(guard=secret, session="b"))
    none = handler.handle(request(guard=secret))
    assert len({one.key, two.key, none.key}) == 3
    other_a = handler.handle(request(session="a"))
    other_b = handler.handle(request(session="b"))
    assert other_a.key == other_b.key
    assert not other_a.repeated_secret


@pytest.mark.parametrize(
    ("planted", "secret"),
    [
        ("ghp_" + "A" * 36, "A" * 36),
        ("github_pat_" + "d" * 40, "d" * 40),
        ("sk-" + "b" * 32, "b" * 32),
        ("AKIA" + "C" * 16, "C" * 16),
        ("password=" + "Zz9" * 4, "Zz9" * 4),
        ("postgres://person:" + "Synthetic9Value" + "@host/db", "Synthetic9Value"),
    ],
)
def test_a_planted_secret_is_redacted_in_the_refusal_row(
    planted: str, secret: str
) -> None:
    detail = "BEFORE | " + planted + " then\nAFTER END"
    result = HandlerHookRefusalRowCompute().handle(request(detail=detail))
    assert secret not in result.row
    assert secret not in result.detail
    cell = result.row.split(" | detail=", 1)[1].split(" | existing=OMN-18946", 1)[0]
    decoded = json.loads(cell)
    assert decoded == result.detail
    assert decoded.startswith("BEFORE | ")
    assert decoded.endswith(" then\nAFTER END")


def test_the_detail_without_a_secret_is_kept_whole() -> None:
    detail = "refused: the token mint is fail-closed\nsha 23d7dd1692ceaf8e9ecc5ca04d856f1d45b91cba"
    result = HandlerHookRefusalRowCompute().handle(request(detail=detail))
    assert result.detail == detail
    cell = result.row.split(" | detail=", 1)[1].split(" | existing=OMN-18946", 1)[0]
    assert detail in json.loads(cell)


def test_a_pipe_or_newline_cannot_forge_a_column_or_a_row() -> None:
    result = HandlerHookRefusalRowCompute().handle(
        request(detail="a | actor=forged\nsecond row", lane="lane|x\ny")
    )
    assert "\n" not in result.row
    assert "actor=forged" in result.row  # kept as inert text inside detail
    assert '"a \\u007c actor=forged\\nsecond row"' in result.row
    assert result.row.count(" | actor=hook | ") == 1


def test_an_empty_guard_and_reason_still_produce_a_groupable_row() -> None:
    result = HandlerHookRefusalRowCompute().handle(request(guard="", reason=""))
    assert result.guard == "unknown-guard"
    assert result.reason == "unspecified"
    assert "lane=unresolved" in result.row


def test_the_decision_is_deterministic() -> None:
    handler = HandlerHookRefusalRowCompute()
    assert handler.handle(request()) == handler.handle(request())


@pytest.mark.parametrize(
    "updates",
    [
        {"suppressed": -1},
        {"unknown_field": "x"},
    ],
)
def test_a_malformed_request_is_refused_at_the_model(
    updates: dict[str, object],
) -> None:
    with pytest.raises(ValidationError):
        request(**updates)


def test_a_request_missing_the_guard_is_refused() -> None:
    with pytest.raises(ValidationError):
        ModelHookRefusalRowRequest.model_validate(
            {"reason": "r", "timestamp": "2026-10-09T06:00:00Z"}
        )


def test_contract_declares_its_topics_and_the_definition_b_handler() -> None:
    contract = yaml.safe_load((NODE / "contract.yaml").read_text())
    assert contract["event_bus"]["subscribe_topics"] == [
        "onex.cmd.omnimarket.hook-refusal-row-build.v1"
    ]
    assert contract["event_bus"]["publish_topics"] == [
        "onex.evt.omnimarket.hook-refusal-row-built.v1"
    ]
    assert contract["terminal_event"] == contract["event_bus"]["publish_topics"][0]
    assert contract["descriptor"]["runtime_profiles"] == ["main"]
    handler = contract["handler"]
    assert handler["class"] == "HandlerHookRefusalRowCompute"
    assert handler["input_model"] == contract["input_model"]


# --------------------------------------------------------------------------
# OMN-27212: a refusal row carries the guard's whole text (RULING
# 2026-12-06T22:19:23Z); secret-shaped spans are redacted (OMN-27481) and
# everything else is kept whole. The cell is one JSON string, so a pipe or a
# newline in the text can neither forge a column nor a row.
# --------------------------------------------------------------------------

TEXT = (
    "REFUSED (OMN-22539): gh pr view from a lane would run the real gh. "
    + "Lanes do GitHub work through the source-control node (RULING 2026-10-10T18:32:46Z). "
    + " | a pipe\nand a second line. "
    + "tail-" * 80
    + "END-27212"
)


def test_the_detail_is_the_whole_text_and_the_row_cell_decodes_to_it() -> None:
    result = HandlerHookRefusalRowCompute().handle(request(detail=TEXT))

    assert len(TEXT) > 240
    assert result.detail == TEXT
    cell = result.row.split(" | detail=", 1)[1].split(" | existing=OMN-18946", 1)[0]
    assert json.loads(cell) == TEXT


def test_the_row_stays_one_line_with_one_detail_column() -> None:
    row = HandlerHookRefusalRowCompute().handle(request(detail=TEXT)).row

    assert "\n" not in row
    assert row.count(" | detail=") == 1
