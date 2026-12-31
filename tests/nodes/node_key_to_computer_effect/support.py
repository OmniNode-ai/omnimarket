# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The stand of these tests: a real Postgres, and what onex-api would hand in.

Not real: the key store, the key list and the checked token. The tables are a
copy of the API's migrations 20261213 and 20261231. The API's own tests run
the same handlers behind the real API on the migrations.
"""

from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import psycopg2
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from cryptography.hazmat.primitives.hpke import AEAD, KDF, KEM, Suite

from omnimarket.nodes.node_key_to_computer_effect.models.model_key_to_computer import (
    ModelKeyToComputerLimits,
)

PLANTED = "planted-omn28737-never-leaves"
SAVER = "person-who-saved"
WEB_CLIENT = "web-page-client"
PROVIDER = "openrouter"
LIMITS = ModelKeyToComputerLimits(
    overlay_file="/nowhere/key-to-computer.yaml",
    time_to_collect_s=300,
    ask_every_s=5,
    starts_per_hour=10,
    wrong_codes=5,
    sign_in_max_age_s=600,
    sign_in_ahead_s=60,
    lock_wait_s=2.0,
    keep_months=12,
)
TABLES = """
CREATE TABLE tenants (tenant_id uuid PRIMARY KEY);
CREATE TABLE tenant_inference_credential_winners (
    tenant_id uuid NOT NULL REFERENCES tenants, provider text NOT NULL,
    api_key_ref text NOT NULL, revision bigint NOT NULL,
    PRIMARY KEY (tenant_id, provider));
CREATE TABLE tenant_inference_credential_operations (
    tenant_id uuid NOT NULL REFERENCES tenants, provider text NOT NULL,
    operation_id text NOT NULL, api_key_ref text NOT NULL, revision bigint NOT NULL,
    response jsonb NOT NULL, saved_by_sub text NULL,
    PRIMARY KEY (tenant_id, provider, operation_id));
CREATE TABLE tenant_key_to_computer_requests (
    request_id uuid PRIMARY KEY, tenant_id uuid NOT NULL REFERENCES tenants,
    provider text NOT NULL, api_key_ref text NULL, computer_name text NOT NULL,
    public_key text NOT NULL, collect_digest text NULL,
    state text NOT NULL CHECK (state IN
        ('waiting', 'approved', 'denied', 'closed', 'sent', 'refused')),
    refusal_code text NULL,
    wrong_codes smallint NOT NULL DEFAULT 0 CHECK (wrong_codes BETWEEN 0 AND 5),
    created_at timestamptz NOT NULL, expires_at timestamptz NOT NULL,
    answered_at timestamptz NULL, sent_at timestamptz NULL,
    answered_by_sub text NULL);
"""


def b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def code_of(request_id: str, public_key: bytes) -> str:
    """The code as onex works it out, written here a second time on purpose."""
    said = b"onex-key-to-computer-code-v1\0" + request_id.encode() + b"\0" + public_key
    number = int.from_bytes(hashlib.sha256(said).digest(), "big")
    letters = ""
    for _ in range(8):
        number, place = divmod(number, 20)
        letters += "BCDFGHJKLMNPQRSTVWXZ"[place]
    return f"{letters[:4]}-{letters[4:]}"


def sign_in(**changes: object) -> dict[str, Any]:
    """The claims of a person who signed in at the web page a moment ago."""
    now = int(datetime.now(UTC).timestamp())
    claims = {
        "sub": SAVER,
        "typ": "Bearer",
        "azp": WEB_CLIENT,
        "exp": now + 300,
        "auth_time": now - 5,
        **changes,
    }
    return {name: value for name, value in claims.items() if value is not None}


class Database:
    """onex-api's repository class in small: one transaction, or single statements."""

    def __init__(self, dsn: str) -> None:
        self._dsn = dsn
        self._open: Any = None

    def begin(self) -> None:
        self._open = psycopg2.connect(self._dsn)

    def commit(self) -> None:
        self._open.commit()
        self._open.close()

    def rollback(self) -> None:
        self._open.rollback()
        self._open.close()

    def _run(self, sql: str, params: tuple[Any, ...]) -> tuple[int, list[Any]]:
        conn = self._open or psycopg2.connect(self._dsn)
        try:
            with conn.cursor() as cursor:
                cursor.execute(sql, params)
                rows = cursor.fetchall() if cursor.description else []
                done = cursor.rowcount
            if self._open is None:
                conn.commit()
            return done, rows
        finally:
            if self._open is None:
                conn.close()

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> int:
        return self._run(sql, params)[0]

    def execute_void(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        self._run(sql, params)

    def execute_returning(
        self, sql: str, params: tuple[Any, ...] = ()
    ) -> tuple[Any, ...] | None:
        return self.fetch_one(sql, params)

    def fetch_one(
        self, sql: str, params: tuple[Any, ...] = ()
    ) -> tuple[Any, ...] | None:
        rows = self._run(sql, params)[1]
        return rows[0] if rows else None

    def fetch_all(
        self, sql: str, params: tuple[Any, ...] = ()
    ) -> list[tuple[Any, ...]]:
        return self._run(sql, params)[1]

    def fetch_schema_columns(self, table_name: str) -> list[str]:
        rows = self.fetch_all(
            "SELECT column_name FROM information_schema.columns WHERE table_name = %s",
            (table_name,),
        )
        return [row[0] for row in rows]

    def table_exists(self, table_name: str) -> bool:
        return bool(self.fetch_schema_columns(table_name))


@dataclass
class Host:
    """What onex-api hands in. It counts every use of the database and the key store."""

    dsn: str
    keys: dict[str, str] = field(default_factory=dict)
    database_uses: int = 0
    key_reads: list[str] = field(default_factory=list)
    while_reading: Callable[[], Awaitable[object]] | None = None
    #: References that the key list shows as disconnected.
    disconnected: set[str] = field(default_factory=set)
    while_listing: Callable[[], object] | None = None
    #: What every new use of the database raises.
    broken: Exception | None = None

    def database(self) -> Database:
        self.database_uses += 1
        if self.broken is not None:
            raise self.broken
        return Database(self.dsn)

    def lock_number(self, namespace: str, name: str) -> int:
        digest = hashlib.sha256(f"{namespace}:{name}".encode()).digest()
        return int.from_bytes(digest[:8], "big") % 2**63

    async def stored_key(self, api_key_ref: str) -> str:
        self.key_reads.append(api_key_ref)
        if self.while_reading is not None:
            await self.while_reading()
        return self.keys[api_key_ref]

    def listed_key(self, api_key_ref: str, account: str) -> Mapping[str, Any] | None:
        if self.while_listing is not None:
            self.while_listing()
        if api_key_ref not in self.disconnected:
            return None
        return {"revoked_at": datetime.now(UTC)}

    def web_client(self) -> str:
        return WEB_CLIENT

    def sql(self, statement: str, *args: object) -> list[tuple[Any, ...]]:
        """For the tests' own looks; not counted."""
        return Database(self.dsn).fetch_all(statement, args)

    def replace_key(self) -> None:
        """Another key becomes the current one, as after a second save."""
        self.sql(
            "UPDATE tenant_inference_credential_winners SET api_key_ref = %s",
            f"cred-{uuid4().hex}",
        )

    def end_in(self, seconds: float) -> None:
        """The time of every request ends so many seconds from now."""
        self.sql(
            "UPDATE tenant_key_to_computer_requests SET expires_at ="
            " clock_timestamp() + make_interval(secs => %s)",
            seconds,
        )

    def states(self) -> list[str]:
        return [
            row[0]
            for row in self.sql("SELECT state FROM tenant_key_to_computer_requests")
        ]

    def account_with_key(self) -> str:
        account, ref = str(uuid4()), f"cred-{uuid4().hex}"
        self.keys[ref] = PLANTED
        self.sql("INSERT INTO tenants VALUES (%s)", account)
        self.sql(
            "INSERT INTO tenant_inference_credential_winners VALUES (%s, %s, %s, 1)",
            account,
            PROVIDER,
            ref,
        )
        self.sql(
            "INSERT INTO tenant_inference_credential_operations"
            " VALUES (%s, %s, %s, %s, 1, %s, %s)",
            account,
            PROVIDER,
            uuid4().hex,
            ref,
            json.dumps({"plan": "api", "base_url": None}),
            SAVER,
        )
        return account


@dataclass
class Computer:
    """onex on one computer: its one-time pair opens what the cloud locked."""

    private: X25519PrivateKey = field(default_factory=X25519PrivateKey.generate)

    @property
    def public(self) -> bytes:
        return self.private.public_key().public_bytes_raw()

    def open(self, sealed: str, **bound: str) -> str:
        info = json.dumps(
            {**bound, "v": "onex-key-to-computer-v1"},
            sort_keys=True,
            separators=(",", ":"),
        )
        suite = Suite(KEM.X25519, KDF.HKDF_SHA256, AEAD.AES_256_GCM)
        raw = base64.urlsafe_b64decode(sealed + "=" * (-len(sealed) % 4))
        return suite.decrypt(raw, self.private, info.encode()).decode()
