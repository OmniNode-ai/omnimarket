# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-15504: the handler's own wall-clock bound, declared in the contract.

``HandlerDelegateSkill`` runs inside an auto-wired consumer whose poll loop is
serial: the loop awaits each dispatch before requesting the next record. A
handler that outruns the consumer's ``max_poll_interval_ms`` is therefore not
merely slow — aiokafka evicts the consumer mid-handle, the subsequent commit is
refused with ``UnknownMemberIdError``, the offset never advances, and the same
records are redelivered on rejoin. That cycle does not self-heal: it is a
livelock, and a container restart does not clear it because the committed
offset lives in the broker.

The bound therefore belongs to the handler, not to any one dispatch port. The
runtime port has a wait of its own; the local in-process port has none at all,
so a bound that lived in a port would hold on one transport and not the other.

The value is declared in ``contract.yaml`` rather than hardcoded, and the
loader enforces the one relationship that matters: it must be **strictly
less** than the runtime port's own wait. Equality is what the live defect was
made of — ``wait_timeout_seconds: 300`` against a ``max_poll_interval_ms``
default of ``300000``, a handler whose worst case landed on the eviction
deadline exactly.
"""

from __future__ import annotations

from collections.abc import Mapping
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.handlers.execution_budget_overlay import largest_execution_budget
from omnimarket.handlers.libyaml_loader import load_yaml_text
from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError

if TYPE_CHECKING:
    from omnibase_spi.protocols.storage import ProtocolOverlayStore

_DEFAULT_CONTRACT_PATH = Path(__file__).resolve().parent.parent / "contract.yaml"
_BUDGET_KEY = "handler_execution_budget"
_PORT_CONFIG_KEY = "delegation_runtime_dispatch"
_PORT_WAIT_KEY = "wait_timeout_seconds"
_REAPER_KEY = "delegation_reaper"
_LOSING_CLAIM_KEY = "delegation_losing_claim"


class ModelDelegateSkillHandlerBudget(BaseModel):
    """Contract-derived wall-clock bound for one ``handle()`` invocation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    max_handler_duration_seconds: int = Field(ge=1, le=3600)


def load_handler_execution_budget(
    contract_path: Path = _DEFAULT_CONTRACT_PATH,
) -> ModelDelegateSkillHandlerBudget:
    """Load the handler budget from contract.yaml, refusing an inert one.

    Raises ``ValueError`` when the declaration is missing, when the runtime
    port's wait cannot be read, or when the budget does not strictly pre-empt
    that wait. Each of those is a bound that would not bind, and a bound that
    does not bind reads downstream exactly like one that does.
    """
    raw = load_yaml_text(contract_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"{contract_path} must contain a mapping")

    declared = raw.get(_BUDGET_KEY)
    if not isinstance(declared, dict):
        raise ValueError(f"{contract_path} missing {_BUDGET_KEY} mapping")

    budget = ModelDelegateSkillHandlerBudget.model_validate(declared)

    port_config = raw.get(_PORT_CONFIG_KEY)
    if not isinstance(port_config, dict) or _PORT_WAIT_KEY not in port_config:
        raise ValueError(
            f"{contract_path} missing {_PORT_CONFIG_KEY}.{_PORT_WAIT_KEY}, so the "
            f"{_BUDGET_KEY} margin cannot be verified"
        )
    port_wait = int(port_config[_PORT_WAIT_KEY])

    # OMN-21344: both declared values are floors that follow the largest task
    # class, the site overlay included. The handler bound rises to that class's
    # ceiling and the port wait to its ceiling plus delivery margin, which keeps
    # the bound strictly inside the wait it exists to pre-empt.
    largest = largest_execution_budget()
    if largest is not None:
        ceiling = largest.budget.task_class_timeout_ceiling_seconds
        port_wait = max(
            port_wait, ceiling + largest.budget.terminal_delivery_margin_seconds
        )
        if ceiling > budget.max_handler_duration_seconds:
            budget = ModelDelegateSkillHandlerBudget(
                max_handler_duration_seconds=ceiling
            )

    if budget.max_handler_duration_seconds >= port_wait:
        raise ValueError(
            f"{_BUDGET_KEY}.max_handler_duration_seconds "
            f"({budget.max_handler_duration_seconds}s) must be strictly less than "
            f"{_PORT_CONFIG_KEY}.{_PORT_WAIT_KEY} ({port_wait}s); a handler bound "
            "that does not pre-empt the port's own wait never fires, which is "
            "how the delegate-skill consumer livelocked (OMN-15504)"
        )

    return budget


class ModelDelegationReaperConfig(BaseModel):
    """Contract-owned grace, scan cadence and bounded work per scan."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    grace_seconds: int = Field(strict=True, ge=1)
    max_reaps_per_tick: int = Field(strict=True, ge=1)
    scan_interval_seconds: int = Field(strict=True, ge=1)


def _contract_block(contract_path: Path, key: str) -> dict[object, object]:
    """One top-level mapping of the contract; refused when it is missing."""
    raw = load_yaml_text(contract_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"{contract_path} must contain a mapping")
    declared = raw.get(key)
    if not isinstance(declared, dict):
        raise ValueError(f"{contract_path} missing {key} mapping")
    return declared


def load_delegation_reaper_config(
    contract_path: Path = _DEFAULT_CONTRACT_PATH,
) -> ModelDelegationReaperConfig:
    """Refuse missing or invalid reaper configuration rather than guess a deadline."""
    return ModelDelegationReaperConfig.model_validate(
        _contract_block(contract_path, _REAPER_KEY)
    )


def resolve_delegation_reaper_config(
    contract_path: Path = _DEFAULT_CONTRACT_PATH,
    environ: Mapping[str, str] | None = None,
    *,
    store: ProtocolOverlayStore | None = None,
) -> ModelDelegationReaperConfig:
    """The settings store's ``delegation_reaper`` record, else the contract's block (OMN-18296).

    A record is the whole block: a partial or invalid one is refused, and so is a
    declared store that does not answer. No file is read besides the contract.
    """
    return load_store_setting(
        _REAPER_KEY,
        ModelDelegationReaperConfig,
        environ,
        store=store,
        default=load_delegation_reaper_config(contract_path),
    )


@cache
def process_delegation_reaper_config() -> ModelDelegationReaperConfig:
    """One reading per process, so intake and the reaper hold the same bound.

    The reaper is built at runtime start, which reads it before any command
    arrives. A changed setting takes effect at the next runtime start.
    """
    return resolve_delegation_reaper_config()


class ModelDelegationLosingClaimConfig(BaseModel):
    """Contract-owned read cadence of a delivery that lost its claim (OMN-27775)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    poll_milliseconds: int = Field(strict=True, ge=1)


def load_delegation_losing_claim_config(
    contract_path: Path = _DEFAULT_CONTRACT_PATH,
) -> ModelDelegationLosingClaimConfig:
    """Refuse a missing or invalid block rather than guess a cadence."""
    return ModelDelegationLosingClaimConfig.model_validate(
        _contract_block(contract_path, _LOSING_CLAIM_KEY)
    )


@cache
def process_delegation_losing_claim_config() -> ModelDelegationLosingClaimConfig:
    """The settings store's record, else the contract's block, read once."""
    return load_store_setting(
        _LOSING_CLAIM_KEY,
        ModelDelegationLosingClaimConfig,
        None,
        default=load_delegation_losing_claim_config(),
    )


__all__ = [
    "ModelDelegateSkillHandlerBudget",
    "ModelDelegationLosingClaimConfig",
    "ModelDelegationReaperConfig",
    "NodeOverlayError",
    "load_delegation_losing_claim_config",
    "load_delegation_reaper_config",
    "load_handler_execution_budget",
    "process_delegation_losing_claim_config",
    "process_delegation_reaper_config",
    "resolve_delegation_reaper_config",
]
