# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Give each pytest worker a Postgres server of its own (OMN-19684).

The integration tests create and drop tables and roles. A role belongs to the whole
server, so two workers on one server refuse each other's statements. The job that runs
several workers names one port per worker in ``INTEGRATION_POSTGRES_WORKER_PORTS``; every
test reads its port from ``INTEGRATION_POSTGRES_PORT``, which this sets for the worker.
"""

from __future__ import annotations

from collections.abc import MutableMapping


def use_worker_postgres(environ: MutableMapping[str, str]) -> None:
    """Point ``INTEGRATION_POSTGRES_PORT`` at this worker's own server.

    Nothing changes without workers or without the port list. A worker the list has no
    port for refuses: sharing a server with another worker would fail tests at random.
    """
    worker = environ.get("PYTEST_XDIST_WORKER", "")
    ports = environ.get("INTEGRATION_POSTGRES_WORKER_PORTS", "").split()
    if not worker or not ports:
        return
    index = int(worker.removeprefix("gw"))
    if index >= len(ports):
        raise RuntimeError(
            f"worker {worker} has no Postgres server: INTEGRATION_POSTGRES_WORKER_PORTS names {len(ports)}"
        )
    environ["INTEGRATION_POSTGRES_PORT"] = ports[index]
