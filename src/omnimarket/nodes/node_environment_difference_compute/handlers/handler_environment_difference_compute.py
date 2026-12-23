"""Differences between the rendered manifests of the cloud environments (OMN-28199).

Pure: the only input is the request. Every fact is reduced to a name (the row
subject) and a digest of its state; the digest is compared and then dropped, so
no manifest content other than names can reach the result.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterator

import yaml

from omnimarket.models.model_environment_difference import (
    EnumDeployEnvironment,
    EnumEnvironmentDifferenceKind,
    EnumEnvironmentDifferenceStatus,
    ModelDeclaredEnvironmentDifference,
    ModelEnvironmentDifferenceRequest,
    ModelEnvironmentDifferenceResult,
    ModelEnvironmentDifferenceRow,
)

_Kind = EnumEnvironmentDifferenceKind
_Facts = dict[tuple[_Kind, str], set[str]]
_Document = dict[str, object]

_GENERATED_SUFFIX = re.compile(r"-[2456789bcdfghkmt]{10}$")
_WORKLOAD_KINDS = frozenset(
    {"Deployment", "StatefulSet", "DaemonSet", "ReplicaSet", "Job", "CronJob", "Pod"}
)
_STORE_KINDS = frozenset(
    {
        "InfisicalSecret",
        "SecretStore",
        "ClusterSecretStore",
        "PushSecret",
        "SecretProviderClass",
    }
)


class _UnreadableRenderError(Exception):
    """A render that cannot be compared. Carries no manifest content."""


def _mapping(value: object) -> _Document:
    if value is None:
        return {}
    if not isinstance(value, dict) or not all(isinstance(key, str) for key in value):
        raise _UnreadableRenderError
    return value


def _items(value: object) -> list[_Document]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise _UnreadableRenderError
    return [_mapping(item) for item in value]


def _text(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise _UnreadableRenderError
    return value


def _stable_name(value: object) -> str:
    return _GENERATED_SUFFIX.sub("", _text(value))


def _state(value: object) -> str:
    encoded = json.dumps(value, sort_keys=True, default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _add(facts: _Facts, kind: _Kind, subject: str, value: object = None) -> None:
    facts.setdefault((kind, subject), set()).add(_state(value))


def _documents(manifest: str) -> list[_Document]:
    documents = [
        _mapping(document)
        for document in yaml.safe_load_all(manifest)
        if document is not None
    ]
    if not documents:
        raise _UnreadableRenderError
    return documents


def _image_state(image: str) -> str:
    """Digest, else tag. Registry and repository differ by account, not by build."""
    if "@" in image:
        return image.rsplit("@", 1)[1]
    last = image.rsplit("/", 1)[-1]
    return last.split(":", 1)[1] if ":" in last else "latest"


def _pod_spec(kind: str, document: _Document) -> _Document:
    spec = _mapping(document.get("spec"))
    if kind == "Pod":
        return spec
    if kind == "CronJob":
        spec = _mapping(_mapping(spec.get("jobTemplate")).get("spec"))
    return _mapping(_mapping(spec.get("template")).get("spec"))


def _is_migration(kind: str, name: str, metadata: _Document) -> bool:
    if kind not in {"Job", "CronJob"}:
        return False
    labels = _mapping(metadata.get("labels"))
    return (
        "migrat" in name
        or labels.get("app.kubernetes.io/component") == "database-migration"
        or "omninode/migration-order" in labels
    )


def _volume_secrets(volume: _Document) -> Iterator[str]:
    if volume.get("secret") is not None:
        yield _stable_name(_mapping(volume["secret"]).get("secretName"))
    for source in _items(_mapping(volume.get("projected")).get("sources")):
        if source.get("secret") is not None:
            yield _stable_name(_mapping(source["secret"]).get("name"))


def _container_facts(
    facts: _Facts,
    prefix: str,
    container: _Document,
    configmap_keys: dict[str, set[str]],
) -> None:
    for entry in _items(container.get("env")):
        subject = f"{prefix}/{_text(entry.get('name'))}"
        _add(facts, _Kind.VARIABLE_NAME, subject)
        reference = _mapping(entry.get("valueFrom")).get("secretKeyRef")
        if reference is not None:
            selector = _mapping(reference)
            _add(
                facts,
                _Kind.SECRET_REFERENCE,
                subject,
                [_stable_name(selector.get("name")), _text(selector.get("key"))],
            )
    secrets: list[str] = []
    for source in _items(container.get("envFrom")):
        if source.get("configMapRef") is not None:
            name = _stable_name(_mapping(source["configMapRef"]).get("name"))
            for key in configmap_keys.get(name, set()):
                _add(facts, _Kind.VARIABLE_NAME, f"{prefix}/{key}")
        if source.get("secretRef") is not None:
            secrets.append(_stable_name(_mapping(source["secretRef"]).get("name")))
    if secrets:
        _add(facts, _Kind.SECRET_REFERENCE, f"{prefix}/envFrom", sorted(secrets))


def _workload_facts(
    facts: _Facts,
    kind: str,
    name: str,
    document: _Document,
    configmap_keys: dict[str, set[str]],
) -> None:
    workload = f"{kind}/{name}"
    pod = _pod_spec(kind, document)
    migration = _is_migration(kind, name, _mapping(document.get("metadata")))
    bundle: list[str] = []
    for container in _items(pod.get("initContainers")) + _items(pod.get("containers")):
        prefix = f"{workload}/{_text(container.get('name'))}"
        image = _image_state(_text(container.get("image")))
        if migration:
            bundle.append(image)
        else:
            _add(facts, _Kind.IMAGE_DIGEST, prefix, image)
        _container_facts(facts, prefix, container, configmap_keys)
    if migration:
        _add(facts, _Kind.MIGRATION_BUNDLE, workload, sorted(bundle))
    for volume in _items(pod.get("volumes")):
        secrets = sorted(_volume_secrets(volume))
        if secrets:
            subject = f"{workload}/volume/{_text(volume.get('name'))}"
            _add(facts, _Kind.SECRET_REFERENCE, subject, secrets)


def _external_secret_facts(facts: _Facts, name: str, document: _Document) -> None:
    spec = _mapping(document.get("spec"))
    subject = f"ExternalSecret/{name}"
    rest = {key: value for key, value in spec.items() if key != "data"}
    _add(facts, _Kind.SECRET_STORE_MAPPING, subject, rest)
    for entry in _items(spec.get("data")):
        mapping = {key: value for key, value in entry.items() if key != "secretKey"}
        _add(
            facts,
            _Kind.SECRET_STORE_MAPPING,
            f"{subject}/{_text(entry.get('secretKey'))}",
            mapping,
        )


def _environment_facts(manifest: str) -> _Facts:
    facts: _Facts = {}
    documents = _documents(manifest)
    configmap_keys: dict[str, set[str]] = {}
    for document in documents:
        if _text(document.get("kind")) != "ConfigMap":
            continue
        name = _stable_name(_mapping(document.get("metadata")).get("name"))
        keys = {
            **_mapping(document.get("data")),
            **_mapping(document.get("binaryData")),
        }
        configmap_keys.setdefault(name, set()).update(keys)
        for key in keys:
            _add(facts, _Kind.VARIABLE_NAME, f"ConfigMap/{name}/{key}")
    for document in documents:
        kind = _text(document.get("kind"))
        if kind in _WORKLOAD_KINDS:
            name = _text(_mapping(document.get("metadata")).get("name"))
            _workload_facts(facts, kind, name, document, configmap_keys)
        elif kind == "Secret":
            name = _stable_name(_mapping(document.get("metadata")).get("name"))
            data = _mapping(document.get("data"))
            for key in {**data, **_mapping(document.get("stringData"))}:
                _add(facts, _Kind.SECRET_REFERENCE, f"Secret/{name}/{key}")
        elif kind == "ExternalSecret":
            name = _text(_mapping(document.get("metadata")).get("name"))
            _external_secret_facts(facts, name, document)
        elif kind in _STORE_KINDS:
            name = _text(_mapping(document.get("metadata")).get("name"))
            _add(
                facts,
                _Kind.SECRET_STORE_MAPPING,
                f"{kind}/{name}",
                _mapping(document.get("spec")),
            )
    return facts


def _is_declared(
    states: dict[EnumDeployEnvironment, frozenset[str] | None],
    declarations: list[ModelDeclaredEnvironmentDifference],
) -> bool:
    if not declarations:
        return False
    apart = {env for item in declarations for env in item.environments}
    remaining = {state for env, state in states.items() if env not in apart}
    return len(remaining) == 1


def _rows(
    facts: dict[EnumDeployEnvironment, _Facts],
    declared: list[ModelDeclaredEnvironmentDifference],
) -> list[ModelEnvironmentDifferenceRow]:
    rows: list[ModelEnvironmentDifferenceRow] = []
    for kind, subject in sorted({key for found in facts.values() for key in found}):
        states: dict[EnumDeployEnvironment, frozenset[str] | None] = {}
        groups: dict[frozenset[str], list[EnumDeployEnvironment]] = {}
        for env in EnumDeployEnvironment:
            found = facts[env].get((kind, subject))
            states[env] = None if found is None else frozenset(found)
            if found is not None:
                groups.setdefault(frozenset(found), []).append(env)
        if len(set(states.values())) == 1:
            continue
        rows.append(
            ModelEnvironmentDifferenceRow(
                kind=kind,
                subject=subject,
                present_in=[env for env, state in states.items() if state is not None],
                absent_in=[env for env, state in states.items() if state is None],
                environment_groups=list(groups.values()),
                declared=_is_declared(
                    states,
                    [d for d in declared if (d.kind, d.subject) == (kind, subject)],
                ),
            )
        )
    return rows


class HandlerEnvironmentDifferenceCompute:
    """List every difference between the four renders, declared or undeclared."""

    def handle(
        self, request: ModelEnvironmentDifferenceRequest
    ) -> ModelEnvironmentDifferenceResult:
        facts: dict[EnumDeployEnvironment, _Facts] = {}
        for env in EnumDeployEnvironment:
            try:
                facts[env] = _environment_facts(request.manifests[env])
            except (
                _UnreadableRenderError,
                yaml.YAMLError,
                ValueError,
                TypeError,
                RecursionError,
            ):
                # The exception text quotes the source line, so it is dropped.
                return ModelEnvironmentDifferenceResult(
                    status=EnumEnvironmentDifferenceStatus.ERROR,
                    correlation_id=request.correlation_id,
                    error=f"{env.value}: rendered manifests could not be read",
                )
        rows = _rows(facts, request.declared_differences)
        return ModelEnvironmentDifferenceResult(
            status=EnumEnvironmentDifferenceStatus.COMPARED,
            correlation_id=request.correlation_id,
            rows=rows,
            difference_count=len(rows),
            undeclared_count=sum(not row.declared for row in rows),
        )


__all__ = ["HandlerEnvironmentDifferenceCompute"]
