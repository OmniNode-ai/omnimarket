"""Golden and error chains for node_environment_difference_compute (OMN-28199).

The expected rows below are written by hand from the four fixtures; they are the
oracle, not a snapshot of handler output.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from pydantic import ValidationError

from omnimarket.models.model_environment_difference import (
    ModelDeclaredEnvironmentDifference,
    ModelEnvironmentDifferenceRequest,
    ModelEnvironmentDifferenceResult,
)
from omnimarket.nodes.node_environment_difference_compute.handlers.handler_environment_difference_compute import (
    HandlerEnvironmentDifferenceCompute,
)

pytestmark = pytest.mark.unit

_FIXTURES = Path(__file__).parent / "fixtures"
_ENVS = ("cloud_dev", "staging", "test", "production")
_ALL = list(_ENVS)


def _manifests() -> dict[str, str]:
    return {env: (_FIXTURES / f"{env}.rendered.txt").read_text() for env in _ENVS}


def _run(
    declared: list[dict[str, Any]] | None = None,
    manifests: dict[str, str] | None = None,
) -> ModelEnvironmentDifferenceResult:
    request = ModelEnvironmentDifferenceRequest.model_validate(
        {
            "correlation_id": str(uuid4()),
            "manifests": manifests or _manifests(),
            "declared_differences": declared or [],
        }
    )
    return HandlerEnvironmentDifferenceCompute().handle(request)


def _rows(
    result: ModelEnvironmentDifferenceResult,
) -> dict[tuple[str, str], Any]:
    return {(row.kind.value, row.subject): row for row in result.rows}


def test_variable_in_staging_and_absent_in_production_is_undeclared() -> None:
    result = _run()

    row = _rows(result)[("variable_name", "Deployment/api/api/FEATURE_FLAG")]
    assert "staging" in [env.value for env in row.present_in]
    assert [env.value for env in row.absent_in] == ["production"]
    assert row.declared is False


def test_exactly_the_expected_differences_are_returned() -> None:
    result = _run()

    assert result.status.value == "compared"
    assert set(_rows(result)) == {
        ("image_digest", "Deployment/api/api"),
        ("variable_name", "ConfigMap/runtime-config/SETTINGS_STORE_DECLARATION"),
        ("variable_name", "Deployment/api/api/SETTINGS_STORE_DECLARATION"),
        ("variable_name", "Deployment/api/api/FEATURE_FLAG"),
        ("variable_name", "Deployment/api/api/GATEWAY_DATABASE_NAME"),
        ("secret_reference", "Deployment/api/api/DB_LOGIN"),
        ("secret_store_mapping", "ExternalSecret/api-credentials"),
        ("secret_store_mapping", "ExternalSecret/api-credentials/DB_LOGIN"),
        ("migration_bundle", "Job/cloud-migrate"),
    }
    assert result.difference_count == 9
    assert result.undeclared_count == 9


def test_rows_group_the_environments_that_agree() -> None:
    rows = _rows(_run())

    def groups(kind: str, subject: str) -> list[list[str]]:
        return [[e.value for e in g] for g in rows[(kind, subject)].environment_groups]

    assert groups("image_digest", "Deployment/api/api") == [
        ["cloud_dev"],
        ["staging", "test", "production"],
    ]
    assert groups("migration_bundle", "Job/cloud-migrate") == [
        ["cloud_dev", "staging", "test"],
        ["production"],
    ]


def test_no_value_reaches_the_result() -> None:
    dumped = _run().model_dump_json()

    for leaked in (
        "VALUE-SENTINEL",
        "sha256",
        "a" * 64,
        "slots/",
        "store-test",
        "DB_LOGIN_ADMIN",
        "registry-",
    ):
        assert leaked not in dumped


def test_declaration_covers_only_the_environments_it_names() -> None:
    declared = [
        {
            "kind": "variable_name",
            "subject": "Deployment/api/api/GATEWAY_DATABASE_NAME",
            "environments": ["cloud_dev"],
            "reason": "gateway runs on cloud dev only",
        },
        {
            # FEATURE_FLAG is missing from production, not from test.
            "kind": "variable_name",
            "subject": "Deployment/api/api/FEATURE_FLAG",
            "environments": ["test"],
            "reason": "wrong environment",
        },
    ]

    result = _run(declared)
    rows = _rows(result)

    assert rows[("variable_name", "Deployment/api/api/GATEWAY_DATABASE_NAME")].declared
    assert not rows[("variable_name", "Deployment/api/api/FEATURE_FLAG")].declared
    assert result.difference_count == 9
    assert result.undeclared_count == 8


def test_a_new_divergence_is_not_hidden_by_an_older_declaration() -> None:
    manifests = _manifests()
    manifests["test"] = manifests["test"].replace("b" * 64, "d" * 64, 1)
    declared = [
        {
            "kind": "image_digest",
            "subject": "Deployment/api/api",
            "environments": ["cloud_dev"],
            "reason": "cloud dev runs the newest build",
        }
    ]

    row = _rows(_run(declared, manifests))[("image_digest", "Deployment/api/api")]

    assert row.declared is False


def test_generated_name_suffix_is_not_a_difference() -> None:
    manifests = _manifests()
    manifests["staging"] = manifests["staging"].replace(
        "name: runtime-config", "name: runtime-config-7k9d2mb4tf"
    )

    assert set(_rows(_run(manifests=manifests))) == set(_rows(_run()))


@pytest.mark.parametrize(
    "broken",
    [
        "",
        "just a string\n",
        "kind: ConfigMap\nmetadata:\n  name: x\ndata:\n  K: [VALUE-SENTINEL-broken\n",
        "kind: Deployment\nmetadata:\n  name: {VALUE-SENTINEL-broken: 1}\n",
    ],
)
def test_unreadable_render_is_an_error_without_a_count_or_the_text(
    broken: str,
) -> None:
    manifests = _manifests()
    manifests["production"] = broken

    result = _run(manifests=manifests)

    assert result.status.value == "error"
    assert result.rows == []
    assert result.undeclared_count is None
    assert result.error is not None
    assert "production" in result.error
    assert "VALUE-SENTINEL" not in result.model_dump_json()


def test_all_four_environments_are_required_and_input_is_not_echoed() -> None:
    manifests = _manifests()
    del manifests["test"]

    with pytest.raises(ValidationError) as exc:
        ModelEnvironmentDifferenceRequest.model_validate({"manifests": manifests})

    assert "VALUE-SENTINEL" not in str(exc.value)


def test_declaration_cannot_set_aside_every_environment() -> None:
    with pytest.raises(ValidationError):
        ModelDeclaredEnvironmentDifference.model_validate(
            {
                "kind": "image_digest",
                "subject": "Deployment/api/api",
                "environments": _ALL,
                "reason": "blanket",
            }
        )
