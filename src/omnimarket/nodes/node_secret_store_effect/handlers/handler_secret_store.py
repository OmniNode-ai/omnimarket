# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The secret store EFFECT's handler: resolve, create-only put, list (OMN-20944).

``handle(request: ModelSecretStoreRequest) -> ModelSecretStoreResult``. The
handler is vendor-neutral: it depends only on the omnibase_spi
``ProtocolSecretStore`` seam, and the store behind it comes from the node's
``adapters`` package by the provider the machine's private overlay names.

Naming a secret
---------------
Either a folder and a key, or a ``secret://onex/<folder segments>/<key>``
reference. A reference whose first segment is a namespace the contract's
``reference_namespaces`` declares maps through that namespace's folder and key
template (``secret://onex/captured/<digest>`` is key ``CAPTURED_<digest>`` in
folder ``/captured``). Every folder is relative to the overlay's root folder.

Identity
--------
The overlay names the machine identity's client id and secret by reference.
They resolve at run time from the injected bootstrap ``ProtocolSecretStore``
(the runtime's own store), from the ``NAME=value`` file the overlay's
``identity_file`` names, or, with neither, from ``<onex_home>/credentials.json``,
refused unless mode 0600. No environment variable is required and nothing
deployment specific is committed. A provider that reads a machine-local store
needs no identity at all.

A machine with no overlay block
-------------------------------
Answered ``not_configured``, unless the caller hands the handler the overlay
that machine is read as (``unconfigured_overlay``): the delegation key store
hands it the local one, so a customer laptop with no config resolves from its
own database through this same handler.

Never a value
-------------
The value of a create and of a resolve is a ``SecretStr`` excluded from
serialization, so no event carries one. Logs and ``detail`` name operations,
folders, keys, outcomes and exception types, never a value or a credential.
Every failure is a typed outcome; nothing raises out of ``handle``.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
import yaml
from omnibase_spi.protocols.services import ProtocolSecretStore
from pydantic import SecretStr

from omnimarket.config.service_endpoints import service_endpoint_url
from omnimarket.handlers.node_overlay_reader import (
    NodeOverlayError,
    NodeOverlayNotFoundError,
    load_structured_overlay,
)
from omnimarket.models.overlay_documents.model_secret_store_references_overlay import (
    ModelSecretStoreReferencesOverlay,
)
from omnimarket.models.secret_store.model_secret_store_overlay import (
    ModelSecretStoreOverlay,
    load_secret_store_overlay,
)
from omnimarket.models.secret_store.model_secret_store_request import (
    EnumSecretStoreOperation,
    ModelSecretStoreRequest,
)
from omnimarket.models.secret_store.model_secret_store_result import (
    EnumSecretStoreOutcome,
    ModelSecretStoreResult,
)
from omnimarket.models.secret_store.plain_http_rule import PlainHttpRefusedError
from omnimarket.nodes.node_secret_store_effect.adapters import (
    IdentityFileStore,
    identity_needed,
    missing_overlay_fields,
    secret_store_for,
)

if TYPE_CHECKING:
    from omnibase_infra.cli.store_onex_home_files import StoreOnexHomeFiles

logger = logging.getLogger(__name__)

_CONTRACT_PATH = Path(__file__).resolve().parent.parent / "contract.yaml"
_REFERENCE_PREFIX = service_endpoint_url("internal_targets.secret_reference_prefix")
_SEGMENT = re.compile(r"^[A-Za-z0-9_.-]+$")
#: The shapes of message the node's own adapters raise; anything else is
#: reported by exception type alone, since a foreign store may echo a request.
_SAFE_MESSAGE = re.compile(r"^[a-z]+ (refused|unavailable|rejected|failed)[\w :]*$")


@dataclass(frozen=True)
class _Namespace:
    folder: str
    key_template: str
    #: Whether the overlay may point a name of this namespace at another path.
    overlay_mapped: bool = False


@dataclass(frozen=True)
class _Target:
    folder: str
    key: str | None
    #: The namespace name, when the overlay may remap it.
    alias: str | None = None


@dataclass(frozen=True)
class _Resolved:
    store: ProtocolSecretStore | None = None
    root: str = "/"
    references: Mapping[str, str] | None = None
    refusal: EnumSecretStoreOutcome | None = None
    detail: str | None = None


#: The overlay the settings store renders for this node (OMN-20266): ``secret_store.references`` set through the node command.
_RENDERED_OVERLAY_ID = "node_secret_store_effect"


def _rendered_references() -> Mapping[str, str]:
    """The references the settings store holds, or none when it holds no record of them.

    The customer-path read (OMN-27465): the declared store first; a process that declares none reads the rendered
    overlay under a root its own input names. No overlay clone and no root the resolver adds is searched.

    Raises:
        NodeOverlayError: the rendered overlay is present and invalid; the message names fields, never a value.
    """
    try:
        document = load_structured_overlay(
            _RENDERED_OVERLAY_ID, ModelSecretStoreReferencesOverlay, files=False
        )
    except NodeOverlayNotFoundError:
        return {}
    return document.secret_store.references


class _InvalidRequestError(ValueError):
    """A request whose fields do not name exactly one secret or folder."""


def _load_namespaces(contract_path: Path) -> dict[str, _Namespace]:
    raw = yaml.safe_load(contract_path.read_text(encoding="utf-8"))
    block = raw.get("reference_namespaces") if isinstance(raw, dict) else None
    namespaces: dict[str, _Namespace] = {}
    for name, spec in (block or {}).items():
        if not isinstance(spec, dict):
            raise ValueError(f"{contract_path}: reference namespace {name!r} malformed")
        namespaces[str(name)] = _Namespace(
            folder=_folder(str(spec["folder"])),
            key_template=str(spec["key_template"]),
            overlay_mapped=bool(spec.get("overlay_mapped", False)),
        )
    return namespaces


def _folder(folder: str) -> str:
    """A validated absolute folder with no trailing slash (``/`` for the root)."""
    if not folder.startswith("/"):
        raise _InvalidRequestError("a folder is absolute: it starts with /")
    segments = [s for s in folder.split("/") if s]
    if any(not _SEGMENT.match(s) or s in (".", "..") for s in segments):
        raise _InvalidRequestError("a folder segment is letters, digits, _ . or -")
    return "/" + "/".join(segments)


def _join(root: str, folder: str) -> str:
    if folder == "/":
        return root
    return folder if root == "/" else f"{root}{folder}"


async def http_exchange(
    method: str,
    url: str,
    *,
    params: Mapping[str, str] | None,
    payload: Mapping[str, object] | None,
    headers: Mapping[str, str],
    timeout: float,
) -> tuple[int, dict[str, Any]]:
    """The node's contract-declared HTTP transport: one request, (status, JSON object).

    The store adapters are handed this and open no connection themselves. A
    transport failure raises ``ConnectionError`` naming only the exception
    type; the body is parsed for a JSON object and never surfaced otherwise.
    """
    try:
        async with httpx.AsyncClient(timeout=timeout) as http:
            response = await http.request(
                method,
                url,
                params=dict(params) if params is not None else None,
                json=dict(payload) if payload is not None else None,
                headers=dict(headers),
            )
    except httpx.HTTPError as exc:
        raise ConnectionError(type(exc).__name__) from None
    try:
        body = response.json() if response.content.strip() else {}
    except ValueError:
        body = {}
    return response.status_code, body if isinstance(body, dict) else {}


def _safe_detail(exc: BaseException) -> str:
    message = str(exc)
    if _SAFE_MESSAGE.match(message):
        return f"{type(exc).__name__}: {message}"
    return type(exc).__name__


class HandlerSecretStore:
    """EFFECT: one resolve, create-only put, or folder listing per request.

    Args:
        store: The store to use. With none, the overlay's provider selects one
            from the node's adapters package on the first request.
        overlay: The store addressing. With none, it is read from
            ``<onex_home>/config.yaml``.
        onex_home: The ONEX home holding ``config.yaml`` and
            ``credentials.json``. Defaults to the standard one.
        bootstrap_store: Where the identity's credential references resolve.
            With none, ``<onex_home>/credentials.json``.
        contract_path: The node contract, for ``reference_namespaces``.
        unconfigured_overlay: The overlay a machine with no ``secret_store``
            block is read as. With none, such a machine is ``not_configured``.
        environment: The store environment this handler reads and writes, in
            place of the overlay's ``environment`` (OMN-26566). With none, the
            overlay's.
    """

    def __init__(
        self,
        *,
        store: ProtocolSecretStore | None = None,
        overlay: ModelSecretStoreOverlay | None = None,
        onex_home: Path | None = None,
        bootstrap_store: ProtocolSecretStore | None = None,
        contract_path: Path | None = None,
        unconfigured_overlay: ModelSecretStoreOverlay | None = None,
        environment: str | None = None,
    ) -> None:
        self._environment = environment
        self._store = store
        self._overlay = overlay
        self._onex_home = onex_home
        self._bootstrap_store = bootstrap_store
        self._namespaces = _load_namespaces(contract_path or _CONTRACT_PATH)
        self._unconfigured_overlay = unconfigured_overlay

    def declared_namespace_folder(self, namespace: str) -> str | None:
        """The folder the contract's ``reference_namespaces`` maps ``namespace`` to, or ``None``."""
        declared = self._namespaces.get(namespace)
        return declared.folder if declared is not None else None

    # ------------------------------------------------------------------ naming

    def _parse_reference(self, reference: str) -> _Target:
        if not reference.startswith(_REFERENCE_PREFIX):
            raise _InvalidRequestError("a reference starts with secret://onex/")
        segments = reference[len(_REFERENCE_PREFIX) :].split("/")
        if len(segments) < 1 or any(
            not _SEGMENT.match(s) or s in (".", "..") for s in segments
        ):
            raise _InvalidRequestError(
                "a reference segment is letters, digits, _ . or -"
            )
        *folders, name = segments
        namespace = self._namespaces.get(folders[0]) if folders else None
        if namespace is not None:
            rest = "/".join(folders[1:])
            folder = (
                namespace.folder if not rest else _join(namespace.folder, f"/{rest}")
            )
            return _Target(
                folder=folder,
                key=namespace.key_template.format(name=name),
                alias=name if namespace.overlay_mapped and not rest else None,
            )
        return _Target(folder=_folder("/" + "/".join(folders)), key=name)

    def _target(self, request: ModelSecretStoreRequest) -> _Target:
        if request.operation is EnumSecretStoreOperation.LIST:
            if request.reference is not None or request.key is not None:
                raise _InvalidRequestError("list takes a folder only")
            return _Target(folder=_folder(request.folder or "/"), key=None)
        if (request.reference is None) == (request.key is None):
            raise _InvalidRequestError("name exactly one of reference or key")
        if request.reference is not None:
            if request.folder is not None:
                raise _InvalidRequestError("a reference carries its own folder")
            return self._parse_reference(request.reference)
        key = request.key or ""
        if not _SEGMENT.match(key):
            raise _InvalidRequestError("a key is letters, digits, _ . or -")
        return _Target(folder=_folder(request.folder or "/"), key=key)

    # ---------------------------------------------------------------- the store

    async def _credential(
        self,
        ref: str,
        files: StoreOnexHomeFiles,
        bootstrap: ProtocolSecretStore | None,
    ) -> SecretStr | None:
        if bootstrap is not None:
            value = await bootstrap.get_secret(ref)
            return SecretStr(value) if value else None
        remediation = f"file it in credentials.json under '{ref}' (mode 0600)"
        return SecretStr(files.read_secret(ref, remediation))

    def _bootstrap(
        self, overlay: ModelSecretStoreOverlay
    ) -> ProtocolSecretStore | None:
        """Where the identity's references resolve: injected, the overlay's file, or neither."""
        if self._bootstrap_store is not None:
            return self._bootstrap_store
        if overlay.identity_file is None:
            return None
        relative = Path(overlay.identity_file)
        if relative.is_absolute() or ".." in relative.parts:
            raise _InvalidRequestError("identity_file is a path under the user's home")
        return IdentityFileStore(Path.home() / relative)

    def namespace_folder(self, namespace: str) -> str:
        """The folder the contract declares for ``namespace`` (a folder, never a value); ``KeyError`` when undeclared."""
        return self._namespaces[namespace].folder

    def configured_provider(self) -> str | None:
        """The provider this machine's overlay names, or ``None`` when it names none.

        A machine with no block answers the provider of ``unconfigured_overlay``.
        Reads the overlay only; it never reaches a store or an identity.
        """
        from omnibase_core.errors.model_onex_error import ModelOnexError
        from omnibase_infra.cli.store_onex_home_files import StoreOnexHomeFiles
        from omnibase_infra.doctor.delegation_doctor_support import default_onex_home

        overlay = self._overlay
        if overlay is None:
            files = StoreOnexHomeFiles(self._onex_home or default_onex_home())
            try:
                overlay = load_secret_store_overlay(
                    files.load_config(must_exist=False), source=str(files.config_path)
                )
            except (ModelOnexError, ValueError):
                return None
            overlay = overlay or self._unconfigured_overlay
        return overlay.provider if overlay is not None else None

    async def _resolve_store(self) -> _Resolved:
        """The store and the root folder, or why there is none."""
        from omnibase_core.errors.model_onex_error import ModelOnexError
        from omnibase_infra.cli.store_onex_home_files import StoreOnexHomeFiles
        from omnibase_infra.doctor.delegation_doctor_support import default_onex_home

        misconfigured = EnumSecretStoreOutcome.MISCONFIGURED
        files = StoreOnexHomeFiles(self._onex_home or default_onex_home())
        overlay = self._overlay
        if overlay is None:
            try:
                overlay = load_secret_store_overlay(
                    files.load_config(must_exist=False), source=str(files.config_path)
                )
            except (ModelOnexError, ValueError) as exc:
                return _Resolved(refusal=misconfigured, detail=_detail_of(exc))
            overlay = overlay or self._unconfigured_overlay
            if overlay is None:
                return _Resolved(
                    refusal=EnumSecretStoreOutcome.NOT_CONFIGURED,
                    detail=f"no secret_store block in {files.config_path}",
                )
            self._overlay = overlay
        if self._environment is not None and overlay.environment != self._environment:
            # OMN-26566: the caller names the store environment of this write
            # (a stability tenant key lands where stability reads), not the
            # one the machine's overlay happens to carry.
            overlay = overlay.model_copy(update={"environment": self._environment})
        try:
            root = _folder(overlay.root_folder)
        except _InvalidRequestError as exc:
            return _Resolved(refusal=misconfigured, detail=f"root_folder: {exc}")
        try:
            references = {**overlay.references, **_rendered_references()}
        except NodeOverlayError as exc:
            return _Resolved(refusal=misconfigured, detail=_safe_detail(exc))
        if self._store is not None:
            return _Resolved(store=self._store, root=root, references=references)
        missing = missing_overlay_fields(overlay)
        if missing:
            return _Resolved(
                refusal=misconfigured,
                detail=f"the overlay for provider '{overlay.provider}' lacks {list(missing)}",
            )
        client_id: SecretStr | None = None
        client_secret: SecretStr | None = None
        if identity_needed(overlay.provider):
            if overlay.client_id_ref is None or overlay.client_secret_ref is None:
                return _Resolved(
                    refusal=misconfigured, detail="the overlay names no identity"
                )
            try:
                bootstrap = self._bootstrap(overlay)
                client_id = await self._credential(
                    overlay.client_id_ref, files, bootstrap
                )
                client_secret = await self._credential(
                    overlay.client_secret_ref, files, bootstrap
                )
            except ModelOnexError as exc:
                return _Resolved(refusal=misconfigured, detail=_detail_of(exc))
            except (_InvalidRequestError, PermissionError, OSError) as exc:
                return _Resolved(refusal=misconfigured, detail=_safe_detail(exc))
            if client_id is None or client_secret is None:
                missing_ref = (
                    overlay.client_id_ref
                    if client_id is None
                    else overlay.client_secret_ref
                )
                return _Resolved(
                    refusal=misconfigured,
                    detail=f"the bootstrap store has no entry for '{missing_ref}'",
                )
        try:
            store = secret_store_for(
                overlay,
                client_id=client_id,
                client_secret=client_secret,
                exchange=http_exchange,
            )
        except PlainHttpRefusedError as exc:
            return _Resolved(refusal=misconfigured, detail=str(exc))
        if store is None:
            return _Resolved(
                refusal=misconfigured,
                detail=f"no adapter for provider '{overlay.provider}'",
            )
        self._store = store
        return _Resolved(store=store, root=root, references=references)

    @staticmethod
    def _remapped(target: _Target, references: Mapping[str, str] | None) -> _Target:
        """The target the overlay points a declared name at, or the contract's own."""
        path = references.get(target.alias) if references and target.alias else None
        if path is None:
            return target
        folder, _, key = path.rpartition("/")
        if not _SEGMENT.match(key) or key in (".", ".."):
            raise _InvalidRequestError("an overlay reference ends in a key")
        return _Target(folder=_folder(folder or "/"), key=key)

    # ------------------------------------------------------------------ handle

    async def handle(
        self, request: ModelSecretStoreRequest, *, report_detail: bool = True
    ) -> ModelSecretStoreResult:
        def result(
            outcome: EnumSecretStoreOutcome,
            *,
            folder: str | None = None,
            key: str | None = None,
            keys: tuple[str, ...] = (),
            value: SecretStr | None = None,
            detail: str | None = None,
        ) -> ModelSecretStoreResult:
            if report_detail:
                logger.info(
                    "secret store %s folder=%s key=%s outcome=%s%s",
                    request.operation.value,
                    folder,
                    key,
                    outcome.value,
                    f" detail={detail}" if detail else "",
                )
            return ModelSecretStoreResult(
                operation=request.operation,
                outcome=outcome,
                folder=folder,
                key=key,
                keys=keys,
                value=value,
                detail=detail if report_detail else None,
                correlation_id=request.correlation_id,
            )

        try:
            target = self._target(request)
        except _InvalidRequestError as exc:
            return result(EnumSecretStoreOutcome.INVALID_REQUEST, detail=str(exc))
        if (
            request.operation is EnumSecretStoreOperation.CREATE
            and request.value is None
        ):
            return result(
                EnumSecretStoreOutcome.VALUE_MISSING,
                folder=target.folder,
                key=target.key,
                detail="a create carries its value in process only, never as an event",
            )

        resolved = await self._resolve_store()
        store = resolved.store
        if store is None:
            return result(
                resolved.refusal or EnumSecretStoreOutcome.MISCONFIGURED,
                detail=resolved.detail,
            )
        try:
            target = self._remapped(target, resolved.references)
        except _InvalidRequestError as exc:
            return result(
                EnumSecretStoreOutcome.MISCONFIGURED, detail=f"overlay: {exc}"
            )
        folder = _join(resolved.root, target.folder)
        key = target.key

        try:
            if request.operation is EnumSecretStoreOperation.LIST:
                found = await store.list_keys(prefix=folder)
                base = folder.rstrip("/")
                names = tuple(
                    sorted(
                        k.rpartition("/")[2]
                        for k in found
                        if k.rpartition("/")[0] == base
                    )
                )
                return result(EnumSecretStoreOutcome.LISTED, folder=folder, keys=names)
            full_key = f"{folder.rstrip('/')}/{key}"
            if request.operation is EnumSecretStoreOperation.DELETE:
                removed = await store.delete_secret(full_key)
                return result(
                    EnumSecretStoreOutcome.DELETED
                    if removed
                    else EnumSecretStoreOutcome.NOT_FOUND,
                    folder=folder,
                    key=key,
                )
            if request.operation is EnumSecretStoreOperation.RESOLVE:
                value = await store.get_secret(full_key)
                if value is None:
                    return result(
                        EnumSecretStoreOutcome.NOT_FOUND, folder=folder, key=key
                    )
                return result(
                    EnumSecretStoreOutcome.RESOLVED,
                    folder=folder,
                    key=key,
                    value=SecretStr(value),
                )
            secret = request.value or SecretStr("")  # VALUE_MISSING answered above
            created = await store.set_secret(full_key, secret.get_secret_value())
            return result(
                EnumSecretStoreOutcome.CREATED
                if created
                else EnumSecretStoreOutcome.EXISTS,
                folder=folder,
                key=key,
            )
        except PermissionError as exc:
            outcome = EnumSecretStoreOutcome.REFUSED
            detail = _safe_detail(exc) if report_detail else None
        except (ConnectionError, TimeoutError, OSError) as exc:
            outcome = EnumSecretStoreOutcome.UNREACHABLE
            detail = _safe_detail(exc) if report_detail else None
        except Exception as exc:
            outcome = EnumSecretStoreOutcome.FAILED
            detail = _safe_detail(exc) if report_detail else None
        return result(outcome, folder=folder, key=key, detail=detail)


def _detail_of(exc: BaseException) -> str:
    """A configuration fault's message: it names files and keys, never values."""
    message = getattr(exc, "message", None)
    return str(message) if isinstance(message, str) else str(exc)


__all__ = ["HandlerSecretStore", "http_exchange"]
