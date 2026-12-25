# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The local input limits are overlay values, with no packaged number behind them (OMN-23631).

The local rungs of the packaged ``routing_tiers.yaml`` carry no window and the
local backends of ``bifrost_delegation.yaml`` carry no grounded input budget:
a rung's window is the largest ceiling the code budget overlay names for its
backend, and a pair the overlay does not name is a typed refusal that names the
key. The failing control puts the old packaged 8192 back and shows the golden
assertion turn red. Every fixture is in memory.
"""

from __future__ import annotations

from pathlib import Path
from urllib.parse import urlsplit

import pytest
import yaml

from omnimarket.handlers.node_overlay_reader import NodeOverlayError
from omnimarket.handlers.routing.input_token_bound import input_bound_members
from omnimarket.handlers.routing.measured_correct_ceiling import (
    InputLimitNotDeclaredError,
    required_input_ceiling,
)
from omnimarket.handlers.routing.served_window_reader import ServedWindowReader
from omnimarket.models.delegation.wire import (
    ModelDelegationConfig,
    parse_delegation_config_yaml,
)
from omnimarket.nodes.node_delegation_routing_reducer.handlers import (
    handler_delegation_routing as routing,
)

pytestmark = pytest.mark.unit

_CONFIGS = Path(__file__).resolve().parents[3] / "src" / "omnimarket" / "configs"
_FIXTURE_OVERLAY = (
    Path(__file__).resolve().parents[2]
    / "nodes"
    / "node_delegation_code_budget_compute"
    / "fixtures"
    / "overlays"
    / "node_delegation_code_budget_compute"
    / "overlay.yaml"
)
_HEAVY = "local-heavy-reasoning"
_CODER = "local-coder"
_KEY = "delegation.code_budget.input_ceilings"
_SERVED_WINDOW = 65536
_OLD_PACKAGED_WINDOW = 8192
_TASK_TOKENS = 20000


def _overlay_root(tmp_path: Path, heavy_window: int | None) -> Path:
    """A root holding the fixture overlay with every reasoning class at ``heavy_window``."""
    data = yaml.safe_load(_FIXTURE_OVERLAY.read_text(encoding="utf-8"))
    if heavy_window is None:
        del data["input_ceilings"][_HEAVY]
    else:
        data["input_ceilings"][_HEAVY] = dict.fromkeys(
            data["input_ceilings"][_HEAVY], heavy_window
        )
    root = tmp_path / "overlay_roots"
    target = root / "node_delegation_code_budget_compute" / "overlay.yaml"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(yaml.safe_dump(data), encoding="utf-8")
    return root


def _parse_packaged_tiers() -> ModelDelegationConfig:
    return parse_delegation_config_yaml(
        (_CONFIGS / "routing_tiers.yaml").read_text(encoding="utf-8")
    )


def _rung(config: ModelDelegationConfig, backend: str) -> routing.ModelTierModel:
    return next(m for t in config.tiers for m in t.models if m.backend_ref == backend)


def _offered_backend(
    config: ModelDelegationConfig, task: str, tokens: int
) -> str | None:
    """The backend the local tier offers a ``task`` of ``tokens`` first, or ``None``."""
    local = next(t for t in config.tiers if t.name == "local")
    backends = {
        m.backend_ref: routing.BifrostBackendRef(
            endpoint_url=f"http://{m.backend_ref}.invalid/v1",
            model_name=f"model-{m.backend_ref}",
            timeout_ms=1000,
            max_tokens=256,
        )
        for m in local.models
    }
    selected = routing._select_model_for_task(
        local.models, task, tokens, backends, require_credential=False
    )
    return None if selected is None else selected.backend_ref


def _golden_assertion(config: ModelDelegationConfig) -> None:
    """The window is the overlay's, and a 20000-token research task is offered to the rung."""
    assert _rung(config, _HEAVY).max_context_tokens == _SERVED_WINDOW
    assert _offered_backend(config, "research", _TASK_TOKENS) == _HEAVY


def test_overlay_window_is_the_reasoning_rungs_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A served-window overlay lets the reasoning rung take a task the old 8192 refused."""
    monkeypatch.setenv(
        "ONEX_SKILL_OVERLAY_ROOTS", str(_overlay_root(tmp_path, _SERVED_WINDOW))
    )
    _golden_assertion(_parse_packaged_tiers())


def test_old_packaged_window_turns_the_golden_assertion_red(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Failing control: the injected break puts the packaged 8192 back on the rung."""
    monkeypatch.setenv(
        "ONEX_SKILL_OVERLAY_ROOTS", str(_overlay_root(tmp_path, _SERVED_WINDOW))
    )
    config = _parse_packaged_tiers()
    broken = config.model_copy(
        update={
            "tiers": tuple(
                tier.model_copy(
                    update={
                        "models": tuple(
                            m.model_copy(
                                update={"max_context_tokens": _OLD_PACKAGED_WINDOW}
                            )
                            if m.backend_ref == _HEAVY
                            else m
                            for m in tier.models
                        )
                    }
                )
                for tier in config.tiers
            )
        }
    )
    assert _offered_backend(broken, "research", _TASK_TOKENS) != _HEAVY
    with pytest.raises(AssertionError):
        _golden_assertion(broken)


def test_no_overlay_root_offers_no_packaged_local_rung(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No overlay names the windows, so the packaged local rungs are not offered."""
    empty = tmp_path / "empty_roots"
    empty.mkdir()
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(empty))
    offered = {m.backend_ref for t in _parse_packaged_tiers().tiers for m in t.models}
    assert _CODER not in offered
    assert _HEAVY not in offered


def test_backend_the_overlay_does_not_name_is_a_refusal_naming_its_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(_overlay_root(tmp_path, None)))
    with pytest.raises(InputLimitNotDeclaredError, match=f"{_KEY}.{_HEAVY}"):
        _parse_packaged_tiers()


def test_unreadable_overlay_is_not_a_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "overlay_roots"
    target = root / "node_delegation_code_budget_compute" / "overlay.yaml"
    target.parent.mkdir(parents=True)
    target.write_text("- not\n- a mapping\n", encoding="utf-8")
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(root))
    with pytest.raises(NodeOverlayError) as raised:
        _parse_packaged_tiers()
    assert not isinstance(raised.value, InputLimitNotDeclaredError)


def test_required_ceiling_names_the_key_of_an_unnamed_pair() -> None:
    """The fixture overlay names local-heavy-reasoning research; it does not name local-coder no_such_class."""
    assert required_input_ceiling(_HEAVY, "research") == _OLD_PACKAGED_WINDOW
    with pytest.raises(
        InputLimitNotDeclaredError, match=f"{_KEY}.{_CODER}.no_such_class"
    ):
        required_input_ceiling(_CODER, "no_such_class")


def test_unnamed_summarization_limit_refusal_names_the_settings_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A local-coder summarization with the key unset is refused by settings key, not by a packaged value."""
    data = yaml.safe_load(_FIXTURE_OVERLAY.read_text(encoding="utf-8"))
    data["input_ceilings"][_CODER].pop("summarization", None)
    root = tmp_path / "overlay_roots"
    target = root / "node_delegation_code_budget_compute" / "overlay.yaml"
    target.parent.mkdir(parents=True)
    target.write_text(yaml.safe_dump(data), encoding="utf-8")
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(root))
    with pytest.raises(InputLimitNotDeclaredError) as raised:
        required_input_ceiling(_CODER, "summarization")
    message = str(raised.value)
    assert f"settings key {_KEY}.{_CODER}.summarization is not set" in message
    assert "node_delegation_code_budget_compute" in message
    assert "packaged" not in message


def test_backend_the_overlay_does_not_name_keeps_its_own_declaration() -> None:
    """A local backend of a customer's own, absent from the overlay, is not held to a house value."""
    assert required_input_ceiling("customer-local", "document") is None


def test_dispatch_budget_is_the_overlay_ceiling_and_unnamed_class_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """resolve_backend_grounding_budget reads the overlay for a local backend, and refuses an unnamed class."""
    monkeypatch.setenv(
        "ONEX_SKILL_OVERLAY_ROOTS", str(_overlay_root(tmp_path, _SERVED_WINDOW))
    )
    assert (
        routing.resolve_backend_grounding_budget(_HEAVY, "research") == _SERVED_WINDOW
    )
    with pytest.raises(
        InputLimitNotDeclaredError, match=f"{_KEY}.{_HEAVY}.no_such_class"
    ):
        routing.resolve_backend_grounding_budget(_HEAVY, "no_such_class")


def test_no_packaged_local_limit_remains() -> None:
    """Nothing under src/omnimarket/configs holds a local input limit."""
    tiers = yaml.safe_load(
        (_CONFIGS / "routing_tiers.yaml").read_text(encoding="utf-8")
    )
    local_rungs = [
        m
        for tier in tiers["tiers"]
        for m in tier["models"]
        if m["backend_id"] in {_CODER, _HEAVY}
    ]
    assert local_rungs
    for rung in local_rungs:
        assert "max_context_tokens" not in rung, rung
        assert "fast_path_threshold_tokens" not in rung, rung
    bifrost = yaml.safe_load(
        (_CONFIGS / "bifrost_delegation.yaml").read_text(encoding="utf-8")
    )
    local_backends = [
        b for b in bifrost["backends"] if b["backend_id"] in {_CODER, _HEAVY}
    ]
    assert len(local_backends) == 2
    for backend in local_backends:
        assert "max_grounded_input_tokens" not in backend, backend["backend_id"]
    grounding = yaml.safe_load(
        (_CONFIGS / "grounding_budget_by_task_class.yaml").read_text(encoding="utf-8")
    )
    assert grounding["backends"] == {}


# OMN-23885 AC5: the size of prompt a local server is offered comes from that server.


def _server_get(url: str, timeout: float) -> object:
    """Three lab servers: llama.cpp (two places), an oMLX-shaped one, a small one; a fourth is down."""
    if urlsplit(url).hostname == "lab-down.invalid":
        raise ConnectionRefusedError("refused")
    if url == "http://lab-slots.invalid/props":
        return {"default_generation_settings": {"n_ctx": 524288}, "total_slots": 2}
    if url == "http://lab-small.invalid/props":
        return {"default_generation_settings": {"n_ctx": 32768}, "total_slots": 4}
    if url == "http://lab-long.invalid/v1/models":
        return {"data": [{"id": "served", "max_model_len": 1048576}]}
    if url.endswith("/v1/models"):
        return {"data": [{"id": "served"}]}
    raise ValueError("404")


def _server_post(url: str, body: object, timeout: float) -> object:
    """Each server counts one token per 3.5 characters of the messages it is sent."""
    assert isinstance(body, dict)
    chars = sum(len(m["content"]) for m in body["messages"])
    return {"count": int(chars / 3.5)}


def _member(ref: str) -> routing.ModelTierModel:
    return routing.ModelTierModel(
        id="served",
        backend_ref=ref,
        max_context_tokens=1_000_000,
        use_for=("code_generation",),
    )


def _served_backend(ref: str) -> routing.BifrostBackendRef:
    return routing.BifrostBackendRef(
        endpoint_url=f"http://{ref}.invalid/v1/chat/completions",
        model_name="served",
        timeout_ms=1000,
        max_tokens=16384,
    )


def test_large_prompt_offered_to_every_fitting_server(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A 70,000 character code prompt is offered to every server whose stated window holds it."""
    line = "    total_42 = values[17] + offsets[3]  # row 9\n"
    prompt = (line * (70_000 // len(line) + 1))[:70_000]
    refs = ("lab-slots", "lab-long", "lab-small", "lab-down")
    reader = ServedWindowReader(get_json=_server_get, post_json=_server_post)

    offered = input_bound_members(
        "local",
        tuple(_member(ref) for ref in refs),
        prompt,
        {ref: _served_backend(ref) for ref in refs},
        served=reader,
    )

    assert [m.backend_ref for m in offered] == ["lab-slots", "lab-long"]
    assert "lab-down" in caplog.text
    assert "server unreadable" in caplog.text
