# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-13651: the keyed score, written to and read back from a real, disposable PostgreSQL.

The write runs the feedback reducer into the capsule store migrations; the read is the loop's own. A mock
store cannot show that the evidence survives the column it is kept in, or that two keys are two rows.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from omnimarket.events.capsule_feedback import ModelScoredRuntimeRow
from omnimarket.models.function_generation import (
    ModelPieceSource,
    ModelStoredPieceScore,
    ModelSuppliedPiece,
)
from omnimarket.nodes.node_capsule_effectiveness_feedback_reducer.handlers.handler_capsule_effectiveness_feedback import (
    HandlerCapsuleEffectivenessFeedback,
)
from omnimarket.nodes.node_function_generation_reducer.handlers import pieces
from omnimarket.projection.postgres_sync_database import PostgresSyncProjectionAdapter
from tests.test_omn15359_ac3_replay_real_postgres import local_postgres

_SCHEMA = "omn13651"
_MIGRATIONS = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_projection_capsule_store/migrations"
)


@pytest.fixture
def dsn(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> str:
    """CI's INTEGRATION_POSTGRES_* database when set, else a disposable local one."""
    given = os.environ.get("INTEGRATION_POSTGRES_PASSWORD")
    if given:
        monkeypatch.setenv("PG" + "PASSWORD", given)
        host = os.environ.get("INTEGRATION_POSTGRES_HOST", "localhost")
        port = os.environ.get("INTEGRATION_POSTGRES_PORT", "5432")
        database = os.environ.get("INTEGRATION_POSTGRES_DB", "omnibase_infra")
        user = os.environ.get("INTEGRATION_POSTGRES_USER", "postgres")
        return f"host={host} port={port} dbname={database} user={user}"
    # The imported disposable-PostgreSQL fixture, requested by its own name.
    pg = request.getfixturevalue(local_postgres.__name__)[0]
    return f"host={pg.host} dbname={pg.database} user=postgres"


@pytest.fixture
def store(dsn: str) -> Iterator[tuple[PostgresSyncProjectionAdapter, Any]]:
    import psycopg2

    conn = psycopg2.connect(dsn)
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE")
        cur.execute(f"CREATE SCHEMA {_SCHEMA}")
        cur.execute(f"SET search_path = {_SCHEMA}, public")
        for migration in sorted(_MIGRATIONS.glob("*.sql")):
            cur.execute(migration.read_text(encoding="utf-8"))
    try:
        yield PostgresSyncProjectionAdapter(dsn, schema=_SCHEMA), conn
    finally:
        with conn.cursor() as cur:
            cur.execute(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE")
        conn.close()


def _piece(rule_id: str) -> ModelSuppliedPiece:
    return ModelSuppliedPiece(
        factor="adrs",
        content="Rule: keep every amount a whole number.",
        source_artifact="docs/rules.md",
        source_commit="1" * 40,
        piece_id=rule_id,
    )


def _row(piece: ModelSuppliedPiece, rate: float) -> ModelScoredRuntimeRow:
    return ModelScoredRuntimeRow.model_validate(
        {
            "factor": piece.factor,
            "content": piece.content,
            "source_artifact": piece.source_artifact,
            "source_commit": piece.source_commit,
            "validity_scope": "paired:function_generation",
            "final_success_rate": rate,
            "first_pass_rate": rate,
            "cost_per_success_usd": 0.0,
            "proof_class": "runtime-observed-only",
            "attribution_class": "controlled_intervention",
            "routing_source": "delegation:recorded",
            "event_timestamp": "2026-01-01T00:00:00+00:00",
            "evidence": {
                "piece_id": piece.piece_id,
                "content_revision": pieces.content_hash(piece.content),
                "job_kind": pieces.JOB_KIND,
                "model": "recorded",
                "study": "study-1",
                "paired_cases": 4,
            },
        }
    )


@pytest.mark.integration
def test_two_rules_of_one_file_are_two_stored_rows_and_each_reads_its_own(
    store: tuple[PostgresSyncProjectionAdapter, Any],
) -> None:
    db, conn = store
    helpful, unhelpful = _piece("rule-a"), _piece("rule-b")
    node = HandlerCapsuleEffectivenessFeedback()
    for piece, rate in ((helpful, 1.0), (unhelpful, 0.25), (unhelpful, 0.25)):
        node.project(_row(piece, rate), db)

    columns = tuple(ModelStoredPieceScore.model_fields)
    with conn.cursor() as cur:
        cur.execute(
            f"SELECT {', '.join(columns)}, hit_count FROM {_SCHEMA}.capsule_store"
        )
        stored = cur.fetchall()
    assert sorted(row[-1] for row in stored) == [1, 2]
    scores = tuple(
        ModelStoredPieceScore.model_validate(dict(zip(columns, row, strict=False)))
        for row in stored
    )

    offered = pieces.candidates(
        ModelPieceSource(source_artifact="a.json", source_commit="0" * 40),
        (helpful, unhelpful),
        scores,
        model="recorded",
        min_paired_cases=4,
    )
    lifts = {c.source: c.measured_lift for c in offered}
    revision = pieces.content_hash(helpful.content)
    assert (lifts[f"rule-a@{revision}"], lifts[f"rule-b@{revision}"]) == (1.0, -0.5)
