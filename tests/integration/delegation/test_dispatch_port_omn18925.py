# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Exercise the dispatch port the installed runtime injects into the skill."""

from importlib.metadata import version
from importlib.resources import files
from importlib.util import find_spec
from uuid import uuid4

import pytest
import yaml
from omnibase_infra.handlers.handler_delegation_dispatch_terminal import (
    HandlerDelegationDispatchTerminal,
)

from omnimarket.models.delegation.wire.model_named_test_run_request import (
    ModelNamedTestSpec,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_runtime_delegation_dispatch import (
    DispatchOptionRefusedError,
)
from tests.unit.nodes.node_delegate_skill_orchestrator.test_runtime_dispatch_port import (
    _CapturingEventBus,
    _wired_dispatch_port,
)

pytestmark = pytest.mark.integration

_HANDLER = "omnibase_infra.handlers.handler_delegation_dispatch_port"
_HAS_HANDLER = find_spec(_HANDLER) is not None


def test_dispatch_port_wired_at_runtime_startup() -> None:
    bus = _CapturingEventBus()
    port = _wired_dispatch_port(bus)
    assert port._event_bus is bus
    assert isinstance(port._terminal, HandlerDelegationDispatchTerminal)
    assert type(port).__name__ == "RuntimeDelegationDispatchPort"
    if not _HAS_HANDLER:
        # Only the pre-move pin gets the legacy expectations. The AC36 evidence
        # also imports the new handler, so this release cannot satisfy it.
        assert version("omnibase-infra") == "0.38.113"
        assert type(port).__module__.startswith("omnibase_infra.runtime.")
        return

    node = files("omnibase_infra.nodes.node_delegation_dispatch_port_effect")
    contract = yaml.safe_load(
        node.joinpath("contract.yaml").read_text(encoding="utf-8")
    )
    (route,) = contract["handler_routing"]["handlers"]
    assert route["operation"] == "delegation.dispatch_port"
    assert route["handler"]["module"] == type(port).__module__ == _HANDLER
    assert route["handler"]["name"] == type(port).__name__


@pytest.mark.parametrize(
    ("option", "value", "message"),
    [
        ("model", "explicit-model", "model"),
        ("probe_ladder", object(), "probe_ladder"),
        (
            "named_tests",
            ModelNamedTestSpec(
                workspace_root="/workspace",
                answer_path="answer.py",
                test_ids=("test_answer.py::test_answer",),
            ),
            "workspace",
        ),
    ],
)
async def test_deployed_port_refuses_uncarried_option(
    option: str, value: object, message: str
) -> None:
    bus = _CapturingEventBus()
    port = _wired_dispatch_port(bus)
    expected: type[Exception] = DispatchOptionRefusedError
    if not _HAS_HANDLER:
        expected = ValueError if option == "named_tests" else NotImplementedError

    with pytest.raises(expected, match=message) as refused:
        await port.dispatch(
            prompt="Run the check.",
            task_type="code_generation",
            correlation_id=uuid4(),
            max_tokens=None,
            source_file_path=None,
            source_session_id=None,
            wait=True,
            **{option: value},
        )

    assert bus.published == []
    if _HAS_HANDLER:
        assert isinstance(refused.value, DispatchOptionRefusedError)
        assert refused.value.refusal_code == "dispatch_option_unsupported"
