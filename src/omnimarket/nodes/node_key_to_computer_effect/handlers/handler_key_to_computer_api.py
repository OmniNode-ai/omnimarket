# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The switch of "a key to one computer", and its four HTTP routes (OMN-28737).

Every environment runs the same image, so the feature is off unless the
deployment delivers its overlay file. onex-api builds ``HandlerKeyToComputerApi``
once, calls ``handle`` at its start and serves ``router``.

Who may do what:

* A start and a collect take the cloud key only, never a token.
* An answer and the page's read take only the person who saved the key.
  The handler of each checks that itself.
* The account always comes from the verified credential, never from the body.

No answer, log line or row has the key, the code or a failure's own text: the
text of a key store's error can hold the key. That is why every unexpected
error ends in ``_guarded`` and only its type is logged.
"""

from __future__ import annotations

import logging
import traceback
from collections.abc import Callable, Coroutine, Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from uuid import UUID

import yaml
from fastapi import APIRouter, HTTPException, Request, Response, status
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from omnibase_core.models.container.model_onex_container import ModelONEXContainer
from starlette.exceptions import HTTPException as AnyHTTPException

from omnimarket.nodes.node_key_to_computer_effect.enums.enum_key_send_refusal import (
    KEY_SEND_SENTENCES,
    EnumKeySendRefusal,
)
from omnimarket.nodes.node_key_to_computer_effect.models.model_key_to_computer import (
    Environment,
    ModelAnswerCall,
    ModelCollectCall,
    ModelKeyToComputerAnswer,
    ModelKeyToComputerAnswered,
    ModelKeyToComputerCollect,
    ModelKeyToComputerCollected,
    ModelKeyToComputerLimits,
    ModelKeyToComputerOverlay,
    ModelKeyToComputerShown,
    ModelKeyToComputerStart,
    ModelKeyToComputerStarted,
    ModelKeyToComputerState,
    ModelKeyToComputerSwitch,
    ModelShowCall,
    ModelStartCall,
    RequestId,
)
from omnimarket.nodes.node_key_to_computer_effect.protocols.protocol_key_to_computer_handlers import (
    ANSWER_REQUEST,
    COLLECT_KEY,
    HOST,
    KEY_LOCK,
    SHOW_REQUEST,
    START_REQUEST,
    KeySendRefusedError,
    ProtocolAnswerRequest,
    ProtocolCollectKey,
    ProtocolKeyLock,
    ProtocolShowRequest,
    ProtocolStartRequest,
)
from omnimarket.nodes.node_key_to_computer_effect.protocols.protocol_key_to_computer_host import (
    ProtocolKeyToComputerHost,
)

logger = logging.getLogger(__name__)

SAVES_TABLE = "tenant_inference_credential_operations"
REQUESTS_TABLE = "tenant_key_to_computer_requests"
SAVED_BY_COLUMN = "saved_by_sub"
CLOUD_KEY_HEADER = "x-api-key"

_STATUS: dict[EnumKeySendRefusal, int] = {
    EnumKeySendRefusal.NEEDS_SIGN_IN: 403,
    EnumKeySendRefusal.NEEDS_CLOUD_KEY: 403,
    EnumKeySendRefusal.SIGN_IN_AGAIN: 403,
    EnumKeySendRefusal.NOT_FOUND: 404,
    EnumKeySendRefusal.NOT_YOUR_KEY: 403,
    EnumKeySendRefusal.NO_PERSON: 409,
    EnumKeySendRefusal.WRONG_CODE: 422,
    EnumKeySendRefusal.CLOSED: 409,
    EnumKeySendRefusal.DENIED: 409,
    EnumKeySendRefusal.EXPIRED: 410,
    EnumKeySendRefusal.ANSWERED: 409,
    EnumKeySendRefusal.USED: 409,
    EnumKeySendRefusal.KEY_CHANGED: 409,
    EnumKeySendRefusal.NO_KEY: 404,
    EnumKeySendRefusal.NOT_ALLOWED: 422,
    EnumKeySendRefusal.WRONG_FORM: 422,
    EnumKeySendRefusal.TOO_MANY: 429,
    EnumKeySendRefusal.UNAVAILABLE: 503,
}


#: What FastAPI answers to a body that it cannot read. A test holds these words.
UNREADABLE_BODY = (400, "There was an error parsing the body")


def _log_failure(exc: Exception) -> None:
    """The type and the place of a failure. Its text can hold the key."""
    last = traceback.extract_tb(exc.__traceback__)[-1]
    logger.error(
        "Key to computer failed: %s in %s, line %s",
        type(exc).__name__,
        last.name,
        last.lineno,
    )


class MigrationMissingError(RuntimeError):
    """The feature is on and its migration has not run. The API must not start."""


class HandlerKeyToComputerApi:
    """The switch, read once at the start of the API, and the routes behind it."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self.host: ProtocolKeyToComputerHost = container.get_service(HOST)
        self.limits = container.get_service(ModelKeyToComputerLimits)
        self._lock: ProtocolKeyLock = container.get_service(KEY_LOCK)
        self._start: ProtocolStartRequest = container.get_service(START_REQUEST)
        self._answer: ProtocolAnswerRequest = container.get_service(ANSWER_REQUEST)
        self._collect: ProtocolCollectKey = container.get_service(COLLECT_KEY)
        self._show: ProtocolShowRequest = container.get_service(SHOW_REQUEST)
        #: ``None`` is off.
        self._switched_to: Environment | None = None
        #: ``None``: the database did not answer yet. Otherwise whether the column and
        #: the table are there; that stays so until the next start.
        self._has_tables: bool | None = None

    # --- the switch ---------------------------------------------------------

    def handle(self, request: ModelKeyToComputerSwitch) -> ModelKeyToComputerState:
        """Read the switch once, at the start of the API, and drop old requests.

        Raises when the feature is on and cannot work, so the old copies keep
        serving. A database that does not answer is no such proof: the API
        starts as it always does, and ``ready`` looks again later.
        """
        path = Path(request.overlay_file or self.limits.overlay_file)
        environment = self._environment_in(path)
        self._switched_to, self._has_tables = environment, None
        if environment is None:
            return ModelKeyToComputerState(environment=None, open=False)
        self._lock.prove()
        try:
            self._has_tables = self._migrated()
        except Exception as exc:
            logger.error(
                "Key to computer stays shut: the database did not answer (%s)",
                type(exc).__name__,
            )
            return ModelKeyToComputerState(environment=environment, open=False)
        if not self._has_tables:
            raise MigrationMissingError(
                f"key to computer is on, but {SAVES_TABLE}.{SAVED_BY_COLUMN} or"
                f" {REQUESTS_TABLE} is missing: run the migration first"
            )
        self._start.remove_old_rows()
        return ModelKeyToComputerState(environment=environment, open=True)

    @staticmethod
    def _environment_in(path: Path) -> Environment | None:
        """The name in the overlay file, or ``None``: the feature is off."""
        try:
            text = path.read_text(encoding="utf-8")
        except (FileNotFoundError, NotADirectoryError):
            return None
        except (OSError, ValueError) as exc:
            logger.error("%s is unreadable (%s): off", path.name, type(exc).__name__)
            return None
        try:
            overlay = ModelKeyToComputerOverlay.model_validate(yaml.safe_load(text))
        except (yaml.YAMLError, ValueError) as exc:
            logger.error("%s is not valid (%s): off", path.name, type(exc).__name__)
            return None
        return overlay.environment

    def _migrated(self) -> bool:
        db = self.host.database()
        return SAVED_BY_COLUMN in db.fetch_schema_columns(
            SAVES_TABLE
        ) and db.table_exists(REQUESTS_TABLE)

    def ready(self) -> bool:
        """On, and the database has what it needs. Never raises.

        Asks the database only until the first answer after an outage at the start.
        """
        if self._switched_to is None:
            return False
        if self._has_tables is None:
            # Two requests may both ask here. They get the same answer.
            try:
                self._has_tables = self._migrated()
            except Exception as exc:
                logger.warning(
                    "Key to computer still shut: the database did not answer (%s)",
                    type(exc).__name__,
                )
                return False
            if not self._has_tables:
                logger.error("Key to computer stays shut: its migration has not run")
        return self._has_tables

    def saver(self, request: Request) -> str | None:
        """Whom a save records. ``None`` where the feature is off or shut, and for no person.

        Never raises: a save must not fail because of this feature.
        """
        if self._switched_to is None:
            return None
        person = self._answer.person_of(self._claims(request))
        return person if person is not None and self.ready() else None

    # --- who asks -----------------------------------------------------------

    @staticmethod
    def _claims(request: Request) -> Mapping[str, Any]:
        """The claims that the middleware verified for this request; a cloud key has none."""
        claims = getattr(request.state, "oidc_claims", None)
        return claims if isinstance(claims, Mapping) else {}

    @staticmethod
    def _account(request: Request) -> str:
        return str(UUID(str(request.state.tenant_id)))

    def _account_of_cloud_key(self, request: Request) -> str:
        """The middleware prefers a token over a cloud key, so a token must not be there."""
        if (
            CLOUD_KEY_HEADER not in request.headers
            or "authorization" in request.headers
        ):
            raise KeySendRefusedError(EnumKeySendRefusal.NEEDS_CLOUD_KEY)
        return self._account(request)

    def _environment(self) -> Environment:
        environment = self._switched_to
        if environment is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND)
        return environment

    # --- the routes ---------------------------------------------------------

    @staticmethod
    def _refusal(refused: KeySendRefusedError) -> HTTPException:
        headers = {"Cache-Control": "no-store"}
        if refused.retry_after_s is not None:
            headers["Retry-After"] = str(refused.retry_after_s)
        return HTTPException(
            _STATUS[refused.code],
            detail={
                "code": refused.code.value,
                "message": KEY_SEND_SENTENCES[refused.code],
            },
            headers=headers,
        )

    @staticmethod
    @contextmanager
    def _without_words() -> Iterator[None]:
        """An HTTP error from inside, such as the key store's, is no check of the API.

        ``_guarded`` lets a check out as it is, and this one's text can hold the key.
        """
        try:
            yield
        except AnyHTTPException as exc:
            _log_failure(exc)
            raise KeySendRefusedError(EnumKeySendRefusal.UNAVAILABLE) from None

    async def _guarded(
        self,
        handle: Callable[[Request], Coroutine[Any, Any, Response]],
        request: Request,
    ) -> Response:
        """The switch before everything else, and one way out for every failure."""
        self._environment()
        try:
            if not await run_in_threadpool(self.ready):
                raise KeySendRefusedError(EnumKeySendRefusal.UNAVAILABLE)
            response = await handle(request)
        except KeySendRefusedError as exc:
            refused = exc
        except RequestValidationError:
            # The stock answer repeats what was sent.
            refused = KeySendRefusedError(EnumKeySendRefusal.WRONG_FORM)
        except AnyHTTPException as exc:
            # FastAPI's own answer to a body that it cannot read, or a check of the API.
            if (exc.status_code, exc.detail) != UNREADABLE_BODY:
                exc.headers = {**(exc.headers or {}), "Cache-Control": "no-store"}
                raise
            refused = KeySendRefusedError(EnumKeySendRefusal.WRONG_FORM)
        except Exception as exc:
            _log_failure(exc)
            refused = KeySendRefusedError(EnumKeySendRefusal.UNAVAILABLE)
        else:
            response.headers["Cache-Control"] = "no-store"
            return response
        raise self._refusal(refused) from None

    def router(
        self,
        *,
        cloud_key: Sequence[Any],
        person: Sequence[Any],
        responses: dict[int | str, dict[str, Any]],
    ) -> APIRouter:
        """The four routes. The arguments are the API's own descriptions of them."""
        guarded = self._guarded

        class GuardedRoute(APIRoute):
            def get_route_handler(
                self,
            ) -> Callable[[Request], Coroutine[Any, Any, Response]]:
                handle = super().get_route_handler()

                async def guard(request: Request) -> Response:
                    return await guarded(handle, request)

                return guard

        router = APIRouter(
            prefix="/v1/tenants/me/key-to-computer",
            tags=["key-to-computer"],
            route_class=GuardedRoute,
            responses=responses,
        )

        @router.post(
            "", status_code=status.HTTP_201_CREATED, dependencies=list(cloud_key)
        )
        def start_request(
            body: ModelKeyToComputerStart, request: Request
        ) -> ModelKeyToComputerStarted:
            """onex asks for a key. The code is not in the answer: onex works it out itself."""
            with self._without_words():
                return self._start.handle(
                    ModelStartCall(
                        environment=self._environment(),
                        account=self._account_of_cloud_key(request),
                        body=body,
                    )
                )

        @router.post("/{request_id}/answer", dependencies=list(person))
        def answer_request(
            request_id: RequestId, body: ModelKeyToComputerAnswer, request: Request
        ) -> ModelKeyToComputerAnswered:
            """The person who saved the key says yes, with the code from onex, or no."""
            with self._without_words():
                return self._answer.handle(
                    ModelAnswerCall(
                        environment=self._environment(),
                        account=self._account(request),
                        claims=self._claims(request),
                        request_id=request_id,
                        body=body,
                    )
                )

        @router.post(
            "/{request_id}/collect",
            dependencies=list(cloud_key),
            response_model_exclude_none=True,
        )
        async def collect_key(
            request_id: RequestId, body: ModelKeyToComputerCollect, request: Request
        ) -> ModelKeyToComputerCollected:
            """onex asks whether there is an answer, and gets the key once after a yes."""
            call = ModelCollectCall(
                environment=self._environment(),
                account=self._account_of_cloud_key(request),
                request_id=request_id,
                body=body,
            )
            with self._without_words():
                return await self._collect.handle(call)

        @router.get("/{request_id}", dependencies=list(person))
        def show_request(
            request_id: RequestId, request: Request
        ) -> ModelKeyToComputerShown:
            """What the page shows. Never the code, the public key or the key's reference."""
            with self._without_words():
                return self._show.handle(
                    ModelShowCall(
                        environment=self._environment(),
                        account=self._account(request),
                        claims=self._claims(request),
                        request_id=request_id,
                    )
                )

        return router
