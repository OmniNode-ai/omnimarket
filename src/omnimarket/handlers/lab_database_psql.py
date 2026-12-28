"""The ``psql`` command for the lab database, built from declared settings.

Readers used to run ``docker exec`` into a named database container. That container was
removed, so the connection is a deployment fact: the host's ``POSTGRES_HOST``,
``POSTGRES_PORT`` and ``POSTGRES_USER`` settings. There is no package default.
The password is never put in the argv; ``psql`` reads ``PGPASSWORD`` or ``~/.pgpass``.
"""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence

_SETTINGS = ("POSTGRES_HOST", "POSTGRES_PORT", "POSTGRES_USER")


class LabDatabaseNotDeclaredError(RuntimeError):
    """A connection setting of the lab database is not declared."""


def lab_database_psql_argv(
    database: str,
    psql_args: Sequence[str],
    *,
    environ: Mapping[str, str] | None = None,
) -> list[str]:
    """Return the argv that runs ``psql`` with ``psql_args`` against ``database``.

    Raises :class:`LabDatabaseNotDeclaredError` naming every setting that is unset.
    """
    env = os.environ if environ is None else environ
    values = [env.get(name, "").strip() for name in _SETTINGS]
    missing = [name for name, value in zip(_SETTINGS, values, strict=True) if not value]
    if missing:
        raise LabDatabaseNotDeclaredError(
            f"lab database is not declared; set {', '.join(missing)}"
        )
    host, port, user = values
    return ["psql", "-h", host, "-p", port, "-U", user, "-d", database, *psql_args]


def lab_database_psql_env(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """The child environment: ``PGPASSWORD`` from ``POSTGRES_PASSWORD`` when unset."""
    env = dict(os.environ if environ is None else environ)
    if not env.get("PGPASSWORD") and env.get("POSTGRES_PASSWORD"):
        env["PGPASSWORD"] = env["POSTGRES_PASSWORD"]
    return env


__all__ = [
    "LabDatabaseNotDeclaredError",
    "lab_database_psql_argv",
    "lab_database_psql_env",
]
