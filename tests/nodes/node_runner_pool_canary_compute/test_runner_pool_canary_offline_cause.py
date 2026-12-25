# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27656: the canary names every offline runner with its cause.

Test shape drafted by the lab model through onex delegate, edited by the lane.
"""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_runner_pool_canary_compute.handlers.handler_runner_pool_canary import (
    HandlerRunnerPoolCanary,
    load_pool_rules,
)
from omnimarket.nodes.node_runner_pool_canary_compute.models.model_runner_pool_canary import (
    ModelRunnerListingRow,
    ModelRunnerPoolCanaryRequest,
    ModelRunnerPoolObservation,
)

pytestmark = pytest.mark.unit

POOL = "hp053-ci"
RUNNER = "hp053-ci-runner-4"
LIBPYTHON = "error while loading shared libraries: libpython3.12.so.1.0"


def _read(rows: tuple[ModelRunnerListingRow, ...]):
    pools = [r.pool for r in load_pool_rules()]
    observations = tuple(
        ModelRunnerPoolObservation(
            pool=p,
            job_conclusion="success",
            runner_name=f"{rule.runner_name_prefixes[0]}-1",
            exit_code=0,
        )
        for p, rule in zip(pools, load_pool_rules(), strict=True)
    )
    online = dict.fromkeys(pools, 2)
    online[POOL] = 1
    return HandlerRunnerPoolCanary().handle(
        ModelRunnerPoolCanaryRequest(
            correlation_id="omn-27656",
            observations=observations,
            online_by_pool=online,
            registered_by_pool=dict.fromkeys(pools, 2),
            runners=rows,
        )
    )


def _row(name: str, online: bool, evidence: str = "") -> ModelRunnerListingRow:
    return ModelRunnerListingRow(name=name, pool=POOL, online=online, evidence=evidence)


def _pool(result):
    return next(v for v in result.verdicts if v.pool == POOL)


@pytest.mark.parametrize(
    ("evidence", "cause"),
    [
        (LIBPYTHON, "missing_libpython"),
        ("registration token expired, config removed", "registration_token_expired"),
        ("", "cause_unreported"),
        ("something unclassified", "cause_unreported"),
    ],
)
def test_offline_runner_is_named_with_its_cause(evidence: str, cause: str) -> None:
    result = _read((_row(RUNNER, False, evidence), _row("hp053-ci-runner-5", True)))
    verdict = _pool(result)
    assert [(o.name, o.pool, o.cause) for o in verdict.offline_runners] == [
        (RUNNER, POOL, cause)
    ]
    assert RUNNER in verdict.reason
    assert cause in verdict.reason


def test_every_offline_runner_is_named_not_only_the_first() -> None:
    rows = (_row(RUNNER, False, LIBPYTHON), _row("hp053-ci-runner-6", False))
    verdict = _pool(_read(rows))
    assert {o.name for o in verdict.offline_runners} == {RUNNER, "hp053-ci-runner-6"}


def test_online_runners_are_not_listed_offline() -> None:
    verdict = _pool(_read((_row(RUNNER, True), _row("hp053-ci-runner-5", True))))
    assert verdict.offline_runners == ()
