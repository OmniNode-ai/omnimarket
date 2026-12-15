# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The spec rules, their fixed order, and the placement wait's source.

The handler is pure, so every test here builds its input by hand, calls
``handle`` once and reads the spec off. The golden case is accepted on a
request with a valid repo and ref; each other rule takes one fact away from
valid and names the refusal the contract lands on. The wait tests confirm
the configured value is carried through, the default is 900.0, and the
contract.yaml default matches the model default. The last tests are failing
controls: with one rule removed from a copy of the handler, the input the
real handler refuses reads accepted, so each real answer is shown to depend
on its rule and not on some other accident.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from omnimarket.models.install_probe_spec import (
    ModelInstallProbeSpecConfig,
    ModelInstallProbeSpecInput,
)
from omnimarket.nodes.node_install_probe_spec_compute.handlers.handler_install_probe_spec import (
    HandlerInstallProbeSpec,
)

VALID_SHA = "a" * 40
VALID_REPO = "OmniNode-ai/omnimarket"
VALID_REF = VALID_SHA
VALID_TREE = "abc123tree"
VALID_LANE = "example-lane"
VALID_TICKET = "OMN-19998"
CONFIGURED_WAIT = 420.0
DEFAULT_WAIT = 900.0


def _input(
    *,
    repo: str = VALID_REPO,
    ref: str = VALID_REF,
    tree: str = VALID_TREE,
    lane: str = VALID_LANE,
    ticket: str = VALID_TICKET,
) -> ModelInstallProbeSpecInput:
    """A valid probe spec input, defaulted to the golden case."""
    return ModelInstallProbeSpecInput(
        repo=repo,
        ref=ref,
        tree=tree,
        lane=lane,
        ticket=ticket,
    )


@pytest.mark.unit
def test_a_valid_repo_and_ref_is_accepted() -> None:
    """Golden: a request with a valid repo and a 40-hex ref is accepted."""
    spec = HandlerInstallProbeSpec().handle(_input())
    assert spec.accepted is True
    assert spec.refused_by == ()
    assert spec.reason == ""
    assert spec.repo == VALID_REPO
    assert spec.ref == VALID_REF
    assert spec.lane == VALID_LANE
    assert spec.ticket == VALID_TICKET
    assert spec.placement_wait_s == DEFAULT_WAIT


@pytest.mark.unit
def test_a_missing_repo_is_refused_by_name() -> None:
    """Rule: an empty repo is refused, named in refused_by."""
    spec = HandlerInstallProbeSpec().handle(_input(repo=""))
    assert spec.accepted is False
    assert spec.refused_by == ("repo",)
    assert spec.reason == "probe job spec lacks repo"


@pytest.mark.unit
def test_a_short_sha_ref_is_refused() -> None:
    """Rule: a ref shorter than 40 hex chars is refused."""
    spec = HandlerInstallProbeSpec().handle(_input(ref="abc123"))
    assert spec.accepted is False
    assert spec.refused_by == ("ref",)
    assert spec.reason == "probe job spec lacks ref"


@pytest.mark.unit
def test_an_uppercase_sha_ref_is_refused() -> None:
    """Rule: a ref with uppercase hex is refused (must be lowercase)."""
    spec = HandlerInstallProbeSpec().handle(_input(ref="A" * 40))
    assert spec.accepted is False
    assert spec.refused_by == ("ref",)
    assert spec.reason == "probe job spec lacks ref"


@pytest.mark.unit
def test_an_empty_ref_is_refused() -> None:
    """Rule: an empty ref is refused."""
    spec = HandlerInstallProbeSpec().handle(_input(ref=""))
    assert spec.accepted is False
    assert spec.refused_by == ("ref",)
    assert spec.reason == "probe job spec lacks ref"


@pytest.mark.unit
def test_both_missing_repo_and_bad_ref_are_refused_in_order() -> None:
    """Rule: both repo and ref missing are refused, listed in that order."""
    spec = HandlerInstallProbeSpec().handle(_input(repo="", ref=""))
    assert spec.accepted is False
    assert spec.refused_by == ("repo", "ref")
    assert spec.reason == "probe job spec lacks repo, ref"


@pytest.mark.unit
def test_configured_placement_wait_is_carried_through() -> None:
    """The placement wait comes from the handler's config."""
    handler = HandlerInstallProbeSpec(
        config=ModelInstallProbeSpecConfig(placement_wait_s=CONFIGURED_WAIT)
    )
    spec = handler.handle(_input())
    assert spec.accepted is True
    assert spec.placement_wait_s == CONFIGURED_WAIT


@pytest.mark.unit
def test_default_placement_wait_is_900() -> None:
    """With no config the placement wait is the contract default of 900.0."""
    handler = HandlerInstallProbeSpec()
    spec = handler.handle(_input())
    assert spec.placement_wait_s == DEFAULT_WAIT
    assert spec.placement_wait_s != 90.0


@pytest.mark.unit
def test_refused_spec_still_reports_configured_wait() -> None:
    """A refused spec still carries the configured placement wait."""
    handler = HandlerInstallProbeSpec(
        config=ModelInstallProbeSpecConfig(placement_wait_s=CONFIGURED_WAIT)
    )
    spec = handler.handle(_input(repo=""))
    assert spec.accepted is False
    assert spec.placement_wait_s == CONFIGURED_WAIT


@pytest.mark.unit
def test_contract_yaml_default_matches_model_default() -> None:
    """The contract.yaml placement_wait_s equals ModelInstallProbeSpecConfig()."""
    contract_path = (
        Path(__file__).resolve().parents[4]
        / "src"
        / "omnimarket"
        / "nodes"
        / "node_install_probe_spec_compute"
        / "contract.yaml"
    )
    with open(contract_path) as f:
        contract = yaml.safe_load(f)
    contract_wait = contract["config"]["placement_wait_s"]
    model_default = ModelInstallProbeSpecConfig().placement_wait_s
    assert contract_wait == model_default


# ---------------------------------------------------------------------------
# Failing controls
# ---------------------------------------------------------------------------


class _HandlerWithoutRepoRule(HandlerInstallProbeSpec):
    """A copy of the real handler with the repo validation removed."""

    def _validate_repo(self, request: ModelInstallProbeSpecInput) -> bool:
        return True


@pytest.mark.unit
def test_without_the_repo_rule_a_missing_repo_reads_accepted() -> None:
    """Failing control: the refusal above depends on the repo rule."""
    handler = _HandlerWithoutRepoRule()
    spec = handler.handle(_input(repo=""))
    assert spec.accepted is True


class _HandlerWithoutRefRule(HandlerInstallProbeSpec):
    """A copy of the real handler with the ref validation removed."""

    def _validate_ref(self, request: ModelInstallProbeSpecInput) -> bool:
        return True


@pytest.mark.unit
def test_without_the_ref_rule_a_bad_ref_reads_accepted() -> None:
    """Failing control: the refusal above depends on the ref rule."""
    handler = _HandlerWithoutRefRule()
    spec = handler.handle(_input(ref="short"))
    assert spec.accepted is True
