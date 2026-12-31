# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Send a saved provider key to one computer, once: the four decisions (OMN-28737, AC14 to AC17).

onex starts a request with its cloud key and shows a code. The person who saved
the key signs in on the web page, types the code and says yes. onex then gets
the key once, locked with a public key that it made for this request.

Three rules hold in every function that decides something:

* It is one transaction at READ COMMITTED that first locks what it decides on.
* Each look after the lock is a statement of its own. A statement that waited
  for a row still sees the other tables as they were before the wait, and at
  REPEATABLE READ every later statement would too.
* Time is ``clock_timestamp()``. ``now()`` is the start of the transaction and
  does not move while it waits.

The design was checked with a model before this was written; see
``model-key-to-computer`` in the ticket's evidence.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import math
import secrets
import time
import uuid
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from omnibase_core.models.container.model_onex_container import ModelONEXContainer
from pydantic import SecretStr

from omnimarket.handlers.routing.byok_provider_backends import (
    ByokPlanNotPermittedError,
    require_byok_plan_permitted,
)
from omnimarket.nodes.node_key_to_computer_effect.enums.enum_key_send_refusal import (
    EnumKeySendRefusal,
)
from omnimarket.nodes.node_key_to_computer_effect.models.model_key_lock import (
    ModelKeyToLock,
)
from omnimarket.nodes.node_key_to_computer_effect.models.model_key_to_computer import (
    ModelAnswerCall,
    ModelCollectCall,
    ModelKeyToComputerAnswered,
    ModelKeyToComputerCollected,
    ModelKeyToComputerLimits,
    ModelKeyToComputerShown,
    ModelKeyToComputerStarted,
    ModelShowCall,
    ModelStartCall,
)
from omnimarket.nodes.node_key_to_computer_effect.protocols.protocol_key_to_computer_handlers import (
    HOST,
    KEY_LOCK,
    KeySendRefusedError,
    ProtocolKeyLock,
)
from omnimarket.nodes.node_key_to_computer_effect.protocols.protocol_key_to_computer_host import (
    ProtocolControlDatabase,
    ProtocolKeyToComputerHost,
)

logger = logging.getLogger(__name__)

_LOCK = (
    "SELECT 1 FROM public.tenant_key_to_computer_requests"
    " WHERE request_id = %s AND tenant_id = %s FOR UPDATE"
)


def signed_in_person(claims: Mapping[str, Any], web_client: str) -> str | None:
    """The subject of the person at the web page, or ``None``.

    An account's own machine client gets tokens for this API too, so a verified
    token alone is not a person. The subject is never replaced by a name or an
    email.
    """
    subject = claims.get("sub")
    if (
        claims.get("typ") != "Bearer"
        or claims.get("exp") is None
        or claims.get("azp") != web_client
        or not isinstance(subject, str)
        or not subject
    ):
        return None
    return subject


def _digest(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class _SavedKey:
    api_key_ref: str
    #: ``None``: nobody was recorded when it was saved.
    person: str | None
    plan: str | None
    base_url: str | None


@dataclass(frozen=True)
class _TooMany:
    retry_after_s: int


@dataclass(frozen=True)
class _Opened:
    request_id: str
    collect_secret: str
    expires_at: datetime


@dataclass(frozen=True)
class _Waiting:
    pass


@dataclass(frozen=True)
class _Approved:
    provider: str
    api_key_ref: str
    public_key: str


@dataclass(frozen=True)
class _Shown:
    provider: str
    computer_name: str
    state: str
    created_at: datetime
    expires_at: datetime


class KeyToComputerRequests:
    """The requests in the control-plane database, and what all four handlers share."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self._host: ProtocolKeyToComputerHost = container.get_service(HOST)
        self._limits = container.get_service(ModelKeyToComputerLimits)
        self._lock: ProtocolKeyLock = container.get_service(KEY_LOCK)

    def person_of(self, claims: Mapping[str, Any]) -> str | None:
        return signed_in_person(claims, self._host.web_client())

    def _person(self, claims: Mapping[str, Any]) -> str:
        """Who answers or looks, or a refusal. A token that has ended says nothing here."""
        person, end = self.person_of(claims), claims.get("exp")
        lasts = isinstance(end, int | float) and end > time.time()
        if person is None or not lasts:
            raise KeySendRefusedError(EnumKeySendRefusal.NEEDS_SIGN_IN)
        return person

    def _disconnected(self, tenant_id: str, api_key_ref: str) -> bool:
        """A disconnect does not change the writer's record; only the key list has it.

        The list can be late. A key that it does not show yet counts as connected;
        the key store no longer has a disconnected one.
        """
        row = self._host.listed_key(api_key_ref, tenant_id)
        return row is not None and row["revoked_at"] is not None

    @contextmanager
    def _transaction(self) -> Iterator[ProtocolControlDatabase]:
        db = self._host.database()
        db.begin()
        try:
            db.execute_void("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
            db.execute_void(
                "SELECT set_config('lock_timeout', %s, true)",
                (f"{int(self._limits.lock_wait_s * 1000)}ms",),
            )
            yield db
        except BaseException:
            db.rollback()
            raise
        db.commit()

    def saved_keys(self, tenant_id: str, provider: str) -> list[_SavedKey]:
        """The current key of this provider; more than one only if slots ever come."""
        rows = self._host.database().fetch_all(
            "SELECT w.api_key_ref, o.saved_by_sub, o.response->>'plan',"
            " o.response->>'base_url'"
            " FROM public.tenant_inference_credential_winners w"
            " LEFT JOIN LATERAL ("
            "   SELECT saved_by_sub, response"
            "   FROM public.tenant_inference_credential_operations"
            "   WHERE tenant_id = w.tenant_id AND provider = w.provider"
            "     AND api_key_ref = w.api_key_ref"
            "   ORDER BY revision DESC LIMIT 1) o ON true"
            " WHERE w.tenant_id = %s AND w.provider = %s",
            (tenant_id, provider),
        )
        return [_SavedKey(str(r[0]), r[1], r[2], r[3]) for r in rows]

    def _current_saver(
        self,
        db: ProtocolControlDatabase,
        tenant_id: str,
        provider: str,
        api_key_ref: str,
    ) -> tuple[bool, str | None]:
        """Whether the key is still the current one, and who saved it."""
        row = db.fetch_one(
            "SELECT EXISTS (SELECT 1 FROM public.tenant_inference_credential_winners"
            "  WHERE tenant_id = %s AND provider = %s AND api_key_ref = %s),"
            " (SELECT saved_by_sub FROM public.tenant_inference_credential_operations"
            "  WHERE tenant_id = %s AND provider = %s AND api_key_ref = %s"
            "  ORDER BY revision DESC LIMIT 1)",
            (tenant_id, provider, api_key_ref) * 2,
        )
        if row is None:
            raise RuntimeError("the look at the current key gave no row")
        return bool(row[0]), row[1]

    def remove_old_rows(self) -> None:
        """Drop old requests and the digests of ended ones. Never raises.

        In a transaction of its own: in Postgres a failed statement ends its whole
        transaction, and a start must not fail because of this.
        """
        try:
            with self._transaction() as db:
                db.execute(
                    "DELETE FROM public.tenant_key_to_computer_requests"
                    " WHERE created_at < clock_timestamp() - make_interval(months => %s)",
                    (self._limits.keep_months,),
                )
                # A row that another request holds is left for the next time.
                db.execute(
                    "UPDATE public.tenant_key_to_computer_requests SET collect_digest = NULL"
                    " WHERE request_id IN ("
                    "  SELECT request_id FROM public.tenant_key_to_computer_requests"
                    "  WHERE collect_digest IS NOT NULL AND expires_at <= clock_timestamp()"
                    "  FOR UPDATE SKIP LOCKED)"
                )
        except Exception as exc:
            logger.error(
                "Old key-to-computer requests were not removed (%s)", type(exc).__name__
            )

    def open_request(
        self,
        *,
        tenant_id: str,
        provider: str,
        api_key_ref: str | None,
        computer_name: str,
        public_key: str,
        refusal_code: EnumKeySendRefusal | None,
    ) -> _Opened | _TooMany:
        """Count and write one start. A refused one is written and counted too."""
        bounds = self._limits
        request_id = str(uuid.uuid4())
        secret = secrets.token_urlsafe(32)
        with self._transaction() as db:
            db.execute_void(
                "SELECT pg_advisory_xact_lock(%s)",
                (self._host.lock_number("key_to_computer", tenant_id),),
            )
            counted = db.fetch_one(
                "SELECT count(*), extract(epoch FROM"
                "  min(created_at) + interval '1 hour' - clock_timestamp())"
                " FROM public.tenant_key_to_computer_requests"
                " WHERE tenant_id = %s"
                " AND created_at > clock_timestamp() - interval '1 hour'",
                (tenant_id,),
            )
            if counted is None:
                raise RuntimeError("the count of starts gave no row")
            if counted[0] >= bounds.starts_per_hour:
                return _TooMany(max(1, math.ceil(counted[1])))
            row = db.execute_returning(
                "INSERT INTO public.tenant_key_to_computer_requests"
                " (request_id, tenant_id, provider, api_key_ref, computer_name,"
                "  public_key, collect_digest, state, refusal_code, created_at, expires_at)"
                " SELECT %s, %s, %s, %s, %s, %s, %s, %s, %s, t.at,"
                "  t.at + make_interval(secs => %s)"
                " FROM (SELECT clock_timestamp() AS at) t"
                " RETURNING expires_at",
                (
                    request_id,
                    tenant_id,
                    provider,
                    api_key_ref,
                    computer_name,
                    public_key,
                    _digest(secret) if refusal_code is None else None,
                    "waiting" if refusal_code is None else "refused",
                    None if refusal_code is None else refusal_code.value,
                    bounds.time_to_collect_s,
                ),
            )
            if row is None:
                raise RuntimeError("the start was not written")
        return _Opened(request_id, secret, row[0])

    def answer(
        self,
        *,
        tenant_id: str,
        request_id: str,
        person: str,
        yes: bool,
        signed_in_just_now: bool,
        code_is_right: Callable[[str], bool],
        disconnected: Callable[[str], bool],
    ) -> EnumKeySendRefusal | None:
        """Write the person's answer, or say why not. ``None`` is written.

        ``code_is_right`` gets the request's public key, ``disconnected`` the key's
        reference. A wrong code is counted and committed before it is refused.
        """
        mine = (request_id, tenant_id)
        with self._transaction() as db:
            if db.fetch_one(_LOCK, mine) is None:
                return EnumKeySendRefusal.NOT_FOUND
            row = db.fetch_one(
                "SELECT provider, api_key_ref, state, refusal_code, public_key,"
                " expires_at <= clock_timestamp()"
                " FROM public.tenant_key_to_computer_requests"
                " WHERE request_id = %s AND tenant_id = %s",
                mine,
            )
            if row is None or row[2] == "refused":
                return EnumKeySendRefusal.NOT_FOUND
            provider, api_key_ref, state, refusal_code, public_key, over = row
            current, saver = self._current_saver(db, tenant_id, provider, api_key_ref)
            if saver != person:
                return EnumKeySendRefusal.NOT_YOUR_KEY
            if state == "closed":
                return EnumKeySendRefusal(refusal_code)
            if state != "waiting":
                return EnumKeySendRefusal.ANSWERED
            if over:
                return EnumKeySendRefusal.EXPIRED
            if yes:
                if not signed_in_just_now:
                    return EnumKeySendRefusal.SIGN_IN_AGAIN
                if not code_is_right(public_key):
                    return self._count_wrong_code(db, mine)
                if not current or disconnected(api_key_ref):
                    self._close(db, mine, EnumKeySendRefusal.KEY_CHANGED)
                    return EnumKeySendRefusal.KEY_CHANGED
            # The look at the key list can take longer than the time that was left.
            written = db.execute_returning(
                "UPDATE public.tenant_key_to_computer_requests"
                " SET state = %s, answered_at = clock_timestamp(), answered_by_sub = %s"
                " WHERE request_id = %s AND tenant_id = %s"
                " AND expires_at > clock_timestamp() RETURNING request_id",
                ("approved" if yes else "denied", person, *mine),
            )
        return EnumKeySendRefusal.EXPIRED if written is None else None

    def _count_wrong_code(
        self, db: ProtocolControlDatabase, mine: tuple[str, str]
    ) -> EnumKeySendRefusal:
        row = db.execute_returning(
            "UPDATE public.tenant_key_to_computer_requests"
            " SET wrong_codes = wrong_codes + 1"
            " WHERE request_id = %s AND tenant_id = %s RETURNING wrong_codes",
            mine,
        )
        if row is None:
            raise RuntimeError("the wrong code was not counted")
        if row[0] < self._limits.wrong_codes:
            return EnumKeySendRefusal.WRONG_CODE
        self._close(db, mine, EnumKeySendRefusal.CLOSED)
        return EnumKeySendRefusal.CLOSED

    def _close(
        self,
        db: ProtocolControlDatabase,
        mine: tuple[str, str],
        why: EnumKeySendRefusal,
    ) -> None:
        row = db.execute_returning(
            "UPDATE public.tenant_key_to_computer_requests"
            " SET state = 'closed', refusal_code = %s"
            " WHERE request_id = %s AND tenant_id = %s RETURNING request_id",
            (why.value, *mine),
        )
        if row is None:
            raise RuntimeError("the request was not closed")

    def look_before_collect(
        self, tenant_id: str, request_id: str, secret: str
    ) -> _Waiting | _Approved | EnumKeySendRefusal:
        """What a collect may do now, or why it is refused.

        Nothing is locked: ``mark_sent`` decides again. This look keeps the key
        store from being read for a request that cannot end well.
        """
        db = self._host.database()
        row = db.fetch_one(
            "SELECT collect_digest, state, refusal_code, provider, api_key_ref,"
            " public_key, answered_by_sub, expires_at <= clock_timestamp()"
            " FROM public.tenant_key_to_computer_requests"
            " WHERE request_id = %s AND tenant_id = %s",
            (request_id, tenant_id),
        )
        if row is None or row[1] == "refused":
            return EnumKeySendRefusal.NOT_FOUND
        digest, state, refusal_code, provider, api_key_ref, public_key, person, over = (
            row
        )
        # The mark, and the end of the time, empty the digest. Such a request gives
        # nothing any more, so it may say why.
        if digest is not None and not hmac.compare_digest(digest, _digest(secret)):
            return EnumKeySendRefusal.NOT_FOUND
        ended = {
            "sent": EnumKeySendRefusal.USED,
            "denied": EnumKeySendRefusal.DENIED,
            "closed": refusal_code,
        }.get(state)
        if ended is not None:
            return EnumKeySendRefusal(ended)
        if over or digest is None:
            return EnumKeySendRefusal.EXPIRED
        if state != "approved":
            return _Waiting()
        current, saver = self._current_saver(db, tenant_id, provider, api_key_ref)
        if not current or saver is None or saver != person:
            return EnumKeySendRefusal.KEY_CHANGED
        return _Approved(provider, api_key_ref, public_key)

    def mark_sent(self, tenant_id: str, request_id: str) -> EnumKeySendRefusal | None:
        """Use the request up. ``None``: this call, and no other, may send the key.

        A replacement that commits after the second statement took its view is
        missed. The design names that gap; closing it would make a collect wait
        behind a save.
        """
        mine = (request_id, tenant_id)
        with self._transaction() as db:
            db.fetch_one(_LOCK, mine)
            marked = db.execute_returning(
                "UPDATE public.tenant_key_to_computer_requests r"
                " SET state = 'sent', sent_at = clock_timestamp(), collect_digest = NULL"
                " WHERE r.request_id = %s AND r.tenant_id = %s"
                " AND r.state = 'approved' AND r.expires_at > clock_timestamp()"
                " AND EXISTS (SELECT 1 FROM public.tenant_inference_credential_winners w"
                "  WHERE w.tenant_id = r.tenant_id AND w.provider = r.provider"
                "  AND w.api_key_ref = r.api_key_ref)"
                " RETURNING r.request_id",
                mine,
            )
            if marked is not None:
                return None
            row = db.fetch_one(
                "SELECT state, expires_at <= clock_timestamp()"
                " FROM public.tenant_key_to_computer_requests"
                " WHERE request_id = %s AND tenant_id = %s",
                mine,
            )
        if row is None:
            return EnumKeySendRefusal.NOT_FOUND
        if row[0] == "sent":
            return EnumKeySendRefusal.USED
        return EnumKeySendRefusal.EXPIRED if row[1] else EnumKeySendRefusal.KEY_CHANGED

    def show(
        self, tenant_id: str, request_id: str, person: str
    ) -> _Shown | EnumKeySendRefusal:
        db = self._host.database()
        row = db.fetch_one(
            "SELECT provider, computer_name, state, created_at, expires_at, api_key_ref"
            " FROM public.tenant_key_to_computer_requests"
            " WHERE request_id = %s AND tenant_id = %s",
            (request_id, tenant_id),
        )
        if row is None or row[2] == "refused":
            return EnumKeySendRefusal.NOT_FOUND
        _, saver = self._current_saver(db, tenant_id, row[0], row[5])
        return _Shown(*row[:5]) if saver == person else EnumKeySendRefusal.NOT_YOUR_KEY


class HandlerKeyToComputerStart(KeyToComputerRequests):
    """onex asks for a key. The code is not in the answer: onex works it out itself."""

    def handle(self, request: ModelStartCall) -> ModelKeyToComputerStarted:
        tenant_id, body = request.account, request.body
        self.remove_old_rows()
        api_key_ref, why_not = self._why_not(
            tenant_id, body.provider, self._lock.from_text(body.public_key)
        )
        opened = self.open_request(
            tenant_id=tenant_id,
            provider=body.provider,
            api_key_ref=api_key_ref,
            computer_name=body.computer_name,
            public_key=body.public_key,
            refusal_code=why_not,
        )
        if isinstance(opened, _TooMany):
            logger.warning("Tenant %s is over the limit of key requests", tenant_id)
            raise KeySendRefusedError(
                EnumKeySendRefusal.TOO_MANY, retry_after_s=opened.retry_after_s
            )
        if why_not is not None:
            raise KeySendRefusedError(why_not)
        return ModelKeyToComputerStarted(
            request_id=opened.request_id,
            account_id=tenant_id,
            environment=request.environment,
            collect_secret=opened.collect_secret,
            expires_at=opened.expires_at,
            ask_every_seconds=self._limits.ask_every_s,
        )

    def _why_not(
        self, tenant_id: str, provider: str, public_key: bytes
    ) -> tuple[str | None, EnumKeySendRefusal | None]:
        """The current key, and why it cannot be sent, if it cannot."""
        if not self._lock.usable(public_key):
            return None, EnumKeySendRefusal.WRONG_FORM
        keys = self.saved_keys(tenant_id, provider)
        if not keys:
            return None, EnumKeySendRefusal.NO_KEY
        if len(keys) > 1:
            return None, EnumKeySendRefusal.NOT_ALLOWED
        (key,) = keys
        if self._disconnected(tenant_id, key.api_key_ref):
            return key.api_key_ref, EnumKeySendRefusal.NO_KEY
        if not key.person:
            return key.api_key_ref, EnumKeySendRefusal.NO_PERSON
        if key.base_url:
            return key.api_key_ref, EnumKeySendRefusal.NOT_ALLOWED
        try:
            require_byok_plan_permitted(provider, key.plan or "")
        except ByokPlanNotPermittedError:
            return key.api_key_ref, EnumKeySendRefusal.NOT_ALLOWED
        return key.api_key_ref, None


class HandlerKeyToComputerAnswer(KeyToComputerRequests):
    """The person who saved the key says yes, with the code from onex, or no."""

    def handle(self, request: ModelAnswerCall) -> ModelKeyToComputerAnswered:
        person = self._person(request.claims)
        tenant_id, yes = request.account, request.body.answer == "yes"
        typed = request.body.code.replace("-", "").replace(" ", "").upper()

        def code_is_right(public_key: str) -> bool:
            right = self._lock.code_for(
                request.request_id, self._lock.from_text(public_key)
            ).replace("-", "")
            return hmac.compare_digest(typed.encode("utf-8"), right.encode("ascii"))

        refused = self.answer(
            tenant_id=tenant_id,
            request_id=request.request_id,
            person=person,
            yes=yes,
            signed_in_just_now=self._signed_in_just_now(request.claims),
            code_is_right=code_is_right,
            disconnected=lambda ref: self._disconnected(tenant_id, ref),
        )
        if refused is not None:
            raise KeySendRefusedError(refused)
        return ModelKeyToComputerAnswered(state="approved" if yes else "denied")

    def _signed_in_just_now(self, claims: Mapping[str, Any]) -> bool:
        signed_in_at = claims.get("auth_time")
        if type(signed_in_at) is not int:  # a bool is an int to isinstance
            return False
        age = time.time() - signed_in_at
        return -self._limits.sign_in_ahead_s <= age <= self._limits.sign_in_max_age_s


class HandlerKeyToComputerCollect(KeyToComputerRequests):
    """onex asks whether there is an answer, and gets the key once after a yes.

    The request is used up before the key leaves. If the answer is lost on the
    way, the person starts again; a key is never sent twice.
    """

    async def handle(self, request: ModelCollectCall) -> ModelKeyToComputerCollected:
        tenant_id, request_id = request.account, request.request_id
        found = await asyncio.to_thread(
            self.look_before_collect,
            tenant_id,
            request_id,
            request.body.collect_secret,
        )
        if isinstance(found, EnumKeySendRefusal):
            raise KeySendRefusedError(found)
        if isinstance(found, _Waiting):
            return ModelKeyToComputerCollected(status="waiting")
        await self._still_connected(tenant_id, found.api_key_ref)
        sealed = self._lock.handle(
            ModelKeyToLock(
                key=SecretStr(await self._host.stored_key(found.api_key_ref)),
                public_key=found.public_key,
                environment=request.environment,
                account=tenant_id,
                request_id=request_id,
                provider=found.provider,
            )
        )
        await self._still_connected(tenant_id, found.api_key_ref)
        refused = await asyncio.to_thread(self.mark_sent, tenant_id, request_id)
        if refused is not None:
            raise KeySendRefusedError(refused)
        return ModelKeyToComputerCollected(status="sent", sealed_key=sealed.sealed_key)

    async def _still_connected(self, tenant_id: str, api_key_ref: str) -> None:
        if await asyncio.to_thread(self._disconnected, tenant_id, api_key_ref):
            raise KeySendRefusedError(EnumKeySendRefusal.KEY_CHANGED)


class HandlerKeyToComputerShow(KeyToComputerRequests):
    """What the page shows. Never the code, the public key or the key's reference."""

    def handle(self, request: ModelShowCall) -> ModelKeyToComputerShown:
        person = self._person(request.claims)
        shown = self.show(request.account, request.request_id, person)
        if isinstance(shown, EnumKeySendRefusal):
            raise KeySendRefusedError(shown)
        return ModelKeyToComputerShown(
            provider=shown.provider,
            environment=request.environment,
            computer_name=shown.computer_name,
            state=shown.state,
            created_at=shown.created_at,
            expires_at=shown.expires_at,
        )
