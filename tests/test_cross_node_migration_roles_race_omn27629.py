# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Two test workers may provision the cross-node migration roles at once (OMN-27629).

On a fresh cluster both can see a role missing. The second CREATE ROLE then met
a unique violation, and every test of that worker ended with an error.
"""

from __future__ import annotations

import threading
import time
from uuid import uuid4

import pytest

from tests.conftest import _CROSS_NODE_MIGRATION_ROLES

pytestmark = [pytest.mark.integration, pytest.mark.timeout(60)]

ROLES = ("app_dashboard", "tenant_projection_writer")


@pytest.mark.parametrize("taken", ROLES)
def test_a_role_another_worker_is_creating_is_no_error(
    integration_postgres_dsn: str, taken: str
) -> None:
    psycopg2 = pytest.importorskip("psycopg2")
    # Own names: the real roles are shared by every worker of this cluster.
    own = {role: f"{role}_{uuid4().hex[:8]}" for role in ROLES}
    sql = _CROSS_NODE_MIGRATION_ROLES
    for role, name in own.items():
        assert role in sql
        sql = sql.replace(role, name)
    admin, other, worker = (psycopg2.connect(integration_postgres_dsn) for _ in "123")
    admin.autocommit = worker.autocommit = True
    raised: list[Exception] = []

    def provision() -> None:
        try:
            worker.cursor().execute(sql)
        except psycopg2.Error as error:
            raised.append(error)

    thread = threading.Thread(target=provision)
    try:
        other.cursor().execute(f"CREATE ROLE {own[taken]}")  # not committed yet
        thread.start()
        with admin.cursor() as cursor:
            for _ in range(200):  # until the worker waits for the other's role
                cursor.execute(
                    "SELECT wait_event_type FROM pg_stat_activity WHERE pid = %s",
                    (worker.info.backend_pid,),
                )
                if cursor.fetchone() == ("Lock",):
                    break
                time.sleep(0.05)
            else:
                pytest.fail("the worker never met the other's role")
            other.commit()
            thread.join(30)
            assert not raised, raised
            cursor.execute(
                "SELECT count(*) FROM pg_roles WHERE rolname = ANY(%s)",
                (list(own.values()),),
            )
            assert cursor.fetchone() == (2,)
    finally:
        other.close()  # ends the wait of a worker that still runs
        if thread.ident is not None:
            thread.join(30)
        with admin.cursor() as cursor:
            for name in own.values():
                cursor.execute(f"DROP ROLE IF EXISTS {name}")
        admin.close()
        worker.close()
