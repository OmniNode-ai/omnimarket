# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-23885 AC7: a local model server with a small window still gets the prompts that fit it.

Since 0.4.363 the whole ``max_tokens`` of the backend was taken off the server's window
before a prompt was offered, so a server whose window is not larger than ``max_tokens``
plus the wrapper margin was skipped for every prompt. The windows below are the measured
ones, each with the output limit it was measured with.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
import yaml
from omnibase_infra.errors import ProtocolConfigurationError

from omnimarket.enums.enum_routing_exclusion import EnumRoutingExclusionReason
from omnimarket.handlers.overlay_store import customer_path_settings
from omnimarket.handlers.routing import served_window_reader
from omnimarket.handlers.routing.input_token_bound import (
    WRAPPER_MARGIN_TOKENS,
    NoOutputRoomError,
    clamp_max_tokens,
    input_token_upper_bound,
)
from omnimarket.handlers.routing.smallest_answer import (
    SMALLEST_ANSWER_OVERLAY_ID,
    smallest_answer_tokens,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports import (
    port_local_delegation_dispatch as port_mod,
)
from omnimarket.nodes.node_delegation_routing_reducer.handlers import (
    handler_delegation_routing as routing,
)

from .test_local_rung_context_ceiling_omn24980 import (
    LOCAL_CODER,
    LOCAL_HEAVY,
    RUNG_ENDPOINT,
    dense_request,
    packaged_ladder,
)

# The imported autouse fixture runs for this module's tests because it is named here.
_AUTOUSE_FIXTURES = (packaged_ladder,)

pytestmark = pytest.mark.unit

NODES = Path(routing.__file__).parents[2]
SHORT_PROMPT = "Explain what this regex does"
#: (window the server states, max_tokens of the backend), as measured on 0.4.363.
MEASURED = ((40960, 65536), (9216, 8192), (9300, 8192))
#: Those that cannot hold ``max_tokens`` beside any prompt.
TOO_SMALL = MEASURED[:2]
#: Windows that hold ``max_tokens``, but not as much prompt again: the largest prompt is the rest.
HOLDS_WHOLE = ((65536, 32768), (32768, 16384), (9300, 8192), (9217, 8192))


def _serve(monkeypatch: pytest.MonkeyPatch, window: int, max_tokens: int) -> None:
    """The only local server states ``window``; its backends declare ``max_tokens``."""

    def get_json(url: str, _timeout: float) -> object:
        if url.endswith("/props"):
            return {"default_generation_settings": {"n_ctx": window}}
        return {"data": [{"id": "served"}]}

    def no_count(_url: str, _body: object, _timeout: float) -> object:
        raise ValueError("no token count route")

    monkeypatch.setattr(
        served_window_reader,
        "_DEFAULT_READER",
        served_window_reader.ServedWindowReader(get_json=get_json, post_json=no_count),
    )
    path = Path(os.environ["BIFROST_CONTRACT_PATH"])
    data = yaml.safe_load(path.read_text())
    for backend in data["backends"]:
        if backend["backend_id"] in {LOCAL_CODER, LOCAL_HEAVY}:
            backend["max_tokens"] = max_tokens
    path.write_text(yaml.safe_dump(data))
    routing._load_bifrost_endpoints.cache_clear()


@pytest.mark.parametrize(("window", "max_tokens"), MEASURED)
def test_small_window_server_is_chosen_for_a_short_prompt(
    window: int, max_tokens: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every place that chooses a server takes the small one for a prompt that fits it."""
    _serve(monkeypatch, window, max_tokens)

    decision = routing.delta(dense_request("code_generation", SHORT_PROMPT))
    assert (decision.tier_name, decision.selected_backend_ref) == ("local", LOCAL_CODER)
    assert (
        routing.first_eligible_tier("code_generation", prompt=SHORT_PROMPT) == "local"
    )
    assert (
        routing.backend_id_for_tier("local", "code_generation", prompt=SHORT_PROMPT)
        == LOCAL_CODER
    )
    pinned = routing.delta(dense_request("document", SHORT_PROMPT, LOCAL_HEAVY))
    assert pinned.selected_backend_ref == LOCAL_HEAVY


@pytest.mark.parametrize(("window", "max_tokens"), MEASURED)
def test_small_window_server_is_the_local_runs_first_choice(
    window: int, max_tokens: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The run without a bus (``onex delegate`` on one computer) starts on it too."""
    _serve(monkeypatch, window, max_tokens)
    dispatcher = object.__new__(port_mod.LocalDelegationDispatchPort)
    held = port_mod._ACTIVE_PROMPT.set(SHORT_PROMPT)
    try:
        first = dispatcher._resolve_initial_backend("code_generation", spread_key="k")
    finally:
        port_mod._ACTIVE_PROMPT.reset(held)
    assert first.backend_id == LOCAL_CODER


def _prompt_of(tokens: int) -> str:
    """A text whose upper bound is ``tokens``: one digit word of a byte per token."""
    return "7" * tokens


def _set_smallest_answer(monkeypatch: pytest.MonkeyPatch, tokens: int | None) -> None:
    """The settings store's record, read through the real reader."""
    document = None if tokens is None else {"smallest_answer_tokens": tokens}
    monkeypatch.setattr(
        customer_path_settings, "declared_store_from_inputs", lambda *_a: object()
    )
    monkeypatch.setattr(
        customer_path_settings, "document_from_store", lambda *_a: document
    )


@pytest.mark.parametrize(("window", "max_tokens"), HOLDS_WHOLE)
def test_a_window_that_holds_the_whole_answer_is_never_asked_for_a_cut_one(
    window: int, max_tokens: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The whole reserve is kept: one prompt token more and the server is not offered the prompt."""
    _serve(monkeypatch, window, max_tokens)
    largest = window - WRAPPER_MARGIN_TOKENS - max_tokens
    decision = routing.delta(dense_request("code_generation", _prompt_of(largest)))
    assert decision.selected_backend_ref == LOCAL_CODER
    assert decision.max_tokens == max_tokens

    over = _prompt_of(largest + 1)
    assert routing.backend_id_for_tier("local", "code_generation", prompt=over) is None
    report = routing.build_routing_exclusion_report(
        dense_request("brief_drafting", over)
    )
    assert (
        f"leaves {max_tokens - 1} for the answer, fewer than the {max_tokens} it needs"
        in report.render()
    )


@pytest.mark.parametrize(("window", "max_tokens"), TOO_SMALL)
def test_the_decision_asks_a_small_server_for_no_more_than_it_holds(
    window: int, max_tokens: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What #8942 repaired stays repaired: prompt, answer and wrapper fit the stated window."""
    _serve(monkeypatch, window, max_tokens)
    for prompt in (SHORT_PROMPT, _prompt_of(window // 2)):
        decision = routing.delta(dense_request("code_generation", prompt))
        assert decision.selected_backend_ref == LOCAL_CODER
        used = input_token_upper_bound(prompt) + WRAPPER_MARGIN_TOKENS
        assert decision.max_tokens == min(max_tokens, window - used)


def test_a_prompt_that_does_not_fit_the_small_server_is_refused_in_plain_words(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _serve(monkeypatch, 9216, 8192)
    prompt = _prompt_of(9216 - WRAPPER_MARGIN_TOKENS)
    assert (
        routing.backend_id_for_tier("local", "code_generation", prompt=prompt) is None
    )

    report = routing.build_routing_exclusion_report(
        dense_request("brief_drafting", prompt)
    )
    local = [c for c in report.candidates if c.tier_name == "local"]
    assert {c.backend_ref for c in local} == {LOCAL_CODER, LOCAL_HEAVY}
    said = (
        "the model server holds 9216 tokens for a prompt and its answer together, and "
        "this prompt of 8192 tokens leaves no room for an answer; send a shorter "
        "prompt, or start the model server with a larger context window"
    )
    for row in local:
        assert row.reason is EnumRoutingExclusionReason.TIER_INPUT_BOUND_EXCEEDED
        assert said in row.render()
    # A pin says the same, and so does the attempt that never went out.
    with pytest.raises(ProtocolConfigurationError, match="holds 9216 tokens"):
        routing.delta(dense_request("document", prompt, LOCAL_HEAVY))
    with pytest.raises(NoOutputRoomError, match="send a shorter prompt"):
        clamp_max_tokens(
            prompt,
            "local",
            LOCAL_CODER,
            8192,
            endpoint_url=RUNG_ENDPOINT,
            model_name="served",
        )


def test_a_useless_rest_is_refused_by_the_stored_shortest_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The value comes from the settings store; one token more of room is enough."""
    _serve(monkeypatch, 9216, 8192)
    _set_smallest_answer(monkeypatch, 700)
    at = _prompt_of(9216 - WRAPPER_MARGIN_TOKENS - 700)
    decision = routing.delta(dense_request("code_generation", at))
    assert (decision.selected_backend_ref, decision.max_tokens) == (LOCAL_CODER, 700)

    over = at + "7"
    assert routing.backend_id_for_tier("local", "code_generation", prompt=over) is None
    report = routing.build_routing_exclusion_report(
        dense_request("brief_drafting", over)
    )
    assert (
        "leaves 699 for the answer, fewer than the 700 it needs; send a shorter prompt"
        in report.render()
    )
    # A backend whose own limit is shorter than the setting is not held to the setting.
    _serve(monkeypatch, 9216, 256)
    short = routing.delta(dense_request("code_generation", over))
    assert (short.selected_backend_ref, short.max_tokens) == (LOCAL_CODER, 256)


def test_with_no_stored_shortest_answer_only_a_full_window_refuses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A customer's install holds no record: no number of ours stands in for it."""
    _serve(monkeypatch, 9216, 8192)
    _set_smallest_answer(monkeypatch, None)
    assert smallest_answer_tokens() is None
    last = _prompt_of(9216 - WRAPPER_MARGIN_TOKENS - 1)
    decision = routing.delta(dense_request("code_generation", last))
    assert (decision.selected_backend_ref, decision.max_tokens) == (LOCAL_CODER, 1)


def test_a_server_with_room_for_the_whole_answer_is_not_asked_and_reads_no_setting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unread(*_args: object) -> object:
        raise AssertionError("the setting was read")

    monkeypatch.setattr(customer_path_settings, "declared_store_from_inputs", unread)
    decision = routing.delta(dense_request("code_generation", SHORT_PROMPT))
    assert (decision.selected_backend_ref, decision.max_tokens) == (LOCAL_CODER, 65536)


def test_the_shortest_answer_is_a_declared_setting() -> None:
    contract = yaml.safe_load(
        (NODES / "node_overlay_setting_set_effect" / "contract.yaml").read_text()
    )
    rows = [
        row
        for row in contract["settable_settings"]
        if row["overlay_id"] == SMALLEST_ANSWER_OVERLAY_ID
    ]
    assert [row["key"] for row in rows] == ["smallest_answer_tokens"]
    assert rows[0]["document_model"].endswith(":ModelSmallestAnswer")
