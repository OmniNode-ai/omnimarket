# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Write the Concord bridge's files from the settings in force.

``render`` writes the session machine's side (the ``concord`` and ``concord-mcp`` launchers and the JSON they read) and
the pod's manifest. It runs from a checkout of this repository, which holds the pod's files. ``account-request`` and ``account-kubeconfig`` make the limited account: a private key that never leaves the
machine, a certificate the cluster signs, and a kubeconfig naming the two files. Nothing here talks to a cluster.
"""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml
from omnibase_spi.protocols.storage import ProtocolOverlayStore
from pydantic import ValidationError

from omnimarket.handlers.overlay_store.customer_path_settings import load_store_setting
from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.models.overlay_documents.model_concord_bridge_overlay import (
    ModelConcordBridgeOverlay,
)
from omnimarket.nodes.node_concord_bridge_effect.models.model_concord_bridge_request import (
    ModelConcordBridgeRequest,
)
from omnimarket.nodes.node_concord_bridge_effect.models.model_concord_bridge_result import (
    ModelConcordBridgeResult,
)
from omnimarket.nodes.node_concord_bridge_effect.models.model_concord_bridge_settings import (
    ModelConcordBridgeSettings,
)

OVERLAY_ID = "node_concord_bridge_effect"
_NODE = Path(__file__).resolve().parents[1]
_POD_FILES = ("delivery.py", "backup.py")
#: The pod's Node module and the manifest that makes it an ES module, a workspace of this repository.
_NODE_WORKSPACE = _NODE.parents[3] / "packages" / "concord-bridge-pod"
_NODE_FILES = ("package.json", "src/handlers/vendor_adapter.ts")
_CONTAINER = "concord"
_WORK = "/work"
_REPO = "/work/repo"
_DATABASE = "/work/repo/.concord/concord.db"
_DELIVERY_SETTINGS = "delivery.json"
_BACKUP_SETTINGS = "backup.json"
_LAUNCHER = """#!{python}
# Written by node_concord_bridge_effect --operation render; the settings are in shim_config.json beside it.
import sys
from pathlib import Path

from omnimarket.nodes.node_concord_bridge_effect.runtime_concord_client import entry

sys.exit(entry(Path(__file__).resolve().with_name("shim_config.json"), sys.argv[1:], Path(sys.argv[0]).name))
"""


def contract_defaults() -> dict[str, Any]:
    raw = yaml.safe_load((_NODE / "contract.yaml").read_text(encoding="utf-8"))
    return dict(raw["settings_defaults"])


def load_settings(
    overrides: Mapping[str, Any] | None = None,
    environ: Mapping[str, str] | None = None,
    *,
    store: ProtocolOverlayStore | None = None,
) -> ModelConcordBridgeSettings:
    """Contract defaults, then the store's values, then the caller's. A store that does not answer refuses."""
    stored = load_store_setting(
        OVERLAY_ID,
        ModelConcordBridgeOverlay,
        environ,
        store=store,
        default=ModelConcordBridgeOverlay(),
    )
    settings = contract_defaults()
    try:
        for layer in (
            stored,
            ModelConcordBridgeOverlay.model_validate(overrides or {}),
        ):
            settings.update(
                layer.model_dump(
                    mode="json", exclude={"schema_version"}, exclude_none=True
                )
            )
        return ModelConcordBridgeSettings.model_validate(settings)
    except ValidationError as exc:
        fields = sorted(
            {".".join(str(part) for part in err["loc"]) for err in exc.errors()}
        )
        raise NodeOverlayError(
            f"{OVERLAY_ID}: the settings are invalid (ValidationError): fields {fields}"
        ) from None


def _app_dir(settings: ModelConcordBridgeSettings) -> str:
    return f"{_WORK}/app/{settings.concord_version}"


def _package_dir(settings: ModelConcordBridgeSettings) -> str:
    return f"{_app_dir(settings)}/node_modules/{settings.concord_package}"


def shim_config(settings: ModelConcordBridgeSettings) -> dict[str, Any]:
    if not settings.kubeconfig:
        raise NodeOverlayError(
            f"{OVERLAY_ID}: kubeconfig is not configured; set it in the settings store or pass it for this run"
        )
    binaries = f"{_app_dir(settings)}/node_modules/.bin"
    return {
        "transport_argv": [
            settings.kubectl,
            "--kubeconfig",
            settings.kubeconfig,
            "--namespace",
            settings.namespace,
            "exec",
            "-i",
            f"{settings.workload_name}-0",
            "--container",
            _CONTAINER,
            "--",
        ],
        "remote_env": {},
        "remote_python": "python3",
        "remote_delivery": "/bridge/delivery.py",
        "remote_concord": [f"{binaries}/concord"],
        "remote_concord_mcp": [f"{binaries}/concord-mcp"],
        "forward_env": list(settings.forward_env),
        "passthrough_commands": list(settings.passthrough_commands),
        "call_timeout_seconds": settings.call_timeout_seconds,
        "poll_seconds": settings.poll_seconds,
        "reconnect_retry_seconds": settings.reconnect_retry_seconds,
        "reconnect_deadline_seconds": settings.reconnect_deadline_seconds,
        "keepalive_seconds": settings.keepalive_seconds,
        "keepalive_timeout_seconds": settings.keepalive_timeout_seconds,
        "replay_tools": list(settings.replay_tools),
        "session_env": settings.session_env,
        "agent_env": settings.agent_env,
        "entrypoint_env": settings.entrypoint_env,
        "max_redeliveries": settings.max_redeliveries,
        "state_dir": settings.state_dir,
    }


def client_launcher(python: str) -> str:
    """The ``concord`` command of the session machine, run by ``python``, which must have this package installed."""
    return _LAUNCHER.format(python=python)


def pod_files(settings: ModelConcordBridgeSettings) -> dict[str, str]:
    """Every file of the pod's ConfigMap: its programs and the settings each reads from beside itself."""
    files = {
        name: (_NODE / "pod" / name).read_text(encoding="utf-8") for name in _POD_FILES
    }
    for name in _NODE_FILES:
        source = _NODE_WORKSPACE / name
        if not source.is_file():
            raise NodeOverlayError(
                f"{OVERLAY_ID}: {source} is missing; render runs from a checkout of omnimarket"
            )
        files[source.name] = source.read_text(encoding="utf-8")
    files[_DELIVERY_SETTINGS] = json.dumps(delivery_settings(settings))
    files[_BACKUP_SETTINGS] = json.dumps(
        {
            "database": _DATABASE,
            "directory": "/backup",
            "interval_seconds": settings.backup_interval_seconds,
            "keep": settings.backup_keep,
        }
    )
    return files


def delivery_settings(settings: ModelConcordBridgeSettings) -> dict[str, Any]:
    """What the pod's delivery reads from the file beside it."""
    return {
        "adapter": [f"{_app_dir(settings)}/bin/node", "/bridge/vendor_adapter.ts"],
        "journal": f"{_WORK}/bridge/offers.db",
        "lock_wait_seconds": settings.lock_wait_seconds,
        "ack_timeout_seconds": settings.ack_timeout_seconds,
        "max_redeliveries": settings.max_redeliveries,
    }


def _env(values: Mapping[str, str]) -> list[dict[str, str]]:
    return [{"name": name, "value": value} for name, value in values.items()]


def manifest(settings: ModelConcordBridgeSettings) -> list[dict[str, Any]]:
    """Namespace, closed ingress, the pod's files, both volumes, the one-pod workload and the exec-only role."""
    name, namespace = settings.workload_name, settings.namespace
    labels = {"app": name}
    meta = {"namespace": namespace, "labels": labels}
    app = _app_dir(settings)
    locked = {
        "allowPrivilegeEscalation": False,
        "capabilities": {"drop": ["ALL"]},
    }
    shared = {
        "HOME": f"{_WORK}/home",
        "CONCORD_REPO_ROOT": _REPO,
        "CONCORD_ALLOWED_ROOTS": _REPO,
        "CONCORD_TELEMETRY_DISABLED": "1",
        "CONCORD_NO_UPDATE_CHECK": "1",
        "CONCORD_BRIDGE_PACKAGE_DIR": _package_dir(settings),
    }
    install = (
        f"mkdir -p {_REPO} {_WORK}/home {_WORK}/bridge {app}/bin\n"
        f"[ -d {_package_dir(settings)} ] || npm install --prefix {app} --no-audit --no-fund "
        f"{settings.concord_package}@{settings.concord_version} >/dev/null\n"
        f"cp /usr/local/bin/node {app}/bin/node\n"
        f"cd {_REPO}\n"
        f"[ -f {_DATABASE} ] || {app}/node_modules/.bin/concord setup --no-mcp --no-adapters --no-global </dev/null\n"
    )
    claim_class = (
        {"storageClassName": settings.storage_class} if settings.storage_class else {}
    )

    def volume_claim(suffix: str, size: str) -> dict[str, Any]:
        return {
            "apiVersion": "v1",
            "kind": "PersistentVolumeClaim",
            "metadata": {"name": f"{name}-{suffix}", **meta},
            "spec": {
                "accessModes": ["ReadWriteOnce"],
                "resources": {"requests": {"storage": size}},
                **claim_class,
            },
        }

    state = {"name": "state", "mountPath": _WORK}
    bridge = {"name": "bridge", "mountPath": "/bridge", "readOnly": True}
    pod_spec: dict[str, Any] = {
        "automountServiceAccountToken": False,
        "terminationGracePeriodSeconds": 5,
        "securityContext": {
            "runAsNonRoot": True,
            "runAsUser": 1000,
            "runAsGroup": 1000,
            "fsGroup": 1000,
            "seccompProfile": {"type": "RuntimeDefault"},
        },
        "initContainers": [
            {
                "name": "install",
                "image": settings.node_image,
                "command": ["sh", "-ec", install],
                "env": _env({**shared, "npm_config_cache": "/tmp/npm"}),
                "securityContext": locked,
                "volumeMounts": [state],
            }
        ],
        "containers": [
            {
                "name": _CONTAINER,
                "image": settings.runtime_image,
                "command": ["sleep", "infinity"],
                "workingDir": _REPO,
                "env": _env(
                    {
                        **shared,
                        "PATH": f"{app}/bin:/usr/local/bin:/usr/bin:/bin",
                        "CONCORD_BRIDGE_BEAT_INTERVAL_MS": str(
                            settings.monitor_beat_milliseconds
                        ),
                    }
                ),
                "resources": settings.resources.model_dump(),
                "securityContext": locked,
                "volumeMounts": [
                    state,
                    bridge,
                    {"name": "backup", "mountPath": "/backup", "readOnly": True},
                ],
            },
            {
                "name": "backup",
                "image": settings.runtime_image,
                "command": ["python3", "/bridge/backup.py"],
                "resources": settings.backup_resources.model_dump(),
                "securityContext": locked,
                "volumeMounts": [
                    state,
                    bridge,
                    {"name": "backup", "mountPath": "/backup"},
                ],
            },
        ],
        "volumes": [
            {"name": "state", "persistentVolumeClaim": {"claimName": f"{name}-state"}},
            {
                "name": "backup",
                "persistentVolumeClaim": {"claimName": f"{name}-backup"},
            },
            {"name": "bridge", "configMap": {"name": f"{name}-bridge"}},
        ],
    }
    if settings.node_selector:
        pod_spec["nodeSelector"] = dict(settings.node_selector)
    pod = f"{name}-0"
    return [
        {
            "apiVersion": "v1",
            "kind": "Namespace",
            "metadata": {
                "name": namespace,
                "labels": {"pod-security.kubernetes.io/enforce": "restricted"},
            },
        },
        {
            "apiVersion": "networking.k8s.io/v1",
            "kind": "NetworkPolicy",
            "metadata": {"name": "deny-all-ingress", **meta},
            "spec": {"podSelector": {}, "policyTypes": ["Ingress"]},
        },
        {
            "apiVersion": "v1",
            "kind": "ConfigMap",
            "metadata": {"name": f"{name}-bridge", **meta},
            "data": pod_files(settings),
        },
        volume_claim("state", settings.state_storage),
        volume_claim("backup", settings.backup_storage),
        {
            "apiVersion": "apps/v1",
            "kind": "StatefulSet",
            "metadata": {"name": name, **meta},
            "spec": {
                "replicas": 1,
                "serviceName": name,
                "selector": {"matchLabels": labels},
                "template": {"metadata": {"labels": labels}, "spec": pod_spec},
            },
        },
        {
            "apiVersion": "rbac.authorization.k8s.io/v1",
            "kind": "Role",
            "metadata": {"name": settings.account_name, **meta},
            "rules": [
                {
                    "apiGroups": [""],
                    "resources": ["pods"],
                    "resourceNames": [pod],
                    "verbs": ["get"],
                },
                {
                    "apiGroups": [""],
                    "resources": ["pods/exec"],
                    "resourceNames": [pod],
                    "verbs": ["create", "get"],
                },
            ],
        },
        {
            "apiVersion": "rbac.authorization.k8s.io/v1",
            "kind": "RoleBinding",
            "metadata": {"name": settings.account_name, **meta},
            "roleRef": {
                "apiGroup": "rbac.authorization.k8s.io",
                "kind": "Role",
                "name": settings.account_name,
            },
            "subjects": [
                {
                    "apiGroup": "rbac.authorization.k8s.io",
                    "kind": "User",
                    "name": settings.account_name,
                }
            ],
        },
    ]


def _write(path: Path, text: str, mode: int = 0o600) -> str:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.chmod(path, mode)
    return str(path)


class HandlerConcordBridge:
    """Write the files of one operation into ``output_dir``."""

    def handle(self, request: ModelConcordBridgeRequest) -> ModelConcordBridgeResult:
        settings = load_settings(request.overrides)
        output = Path(request.output_dir).expanduser().resolve()
        output.mkdir(parents=True, exist_ok=True, mode=0o700)
        if request.operation == "render":
            return ModelConcordBridgeResult(written=self._render(settings, output))
        if request.operation == "account-request":
            return ModelConcordBridgeResult(written=self._request(settings, output))
        return ModelConcordBridgeResult(
            written=self._kubeconfig(settings, output, request)
        )

    def _render(
        self, settings: ModelConcordBridgeSettings, output: Path
    ) -> tuple[str, ...]:
        config = _write(
            output / "shim_config.json", json.dumps(shim_config(settings), indent=2)
        )
        shim = output / "concord"
        _write(
            shim, client_launcher(settings.client_python or sys.executable), mode=0o700
        )
        mcp = output / "concord-mcp"
        mcp.unlink(missing_ok=True)
        mcp.symlink_to(shim.name)
        rendered = _write(
            output / "manifest.yaml",
            yaml.safe_dump_all(manifest(settings), sort_keys=False),
        )
        return (config, str(shim), str(mcp), rendered)

    def _request(
        self, settings: ModelConcordBridgeSettings, output: Path
    ) -> tuple[str, ...]:
        key, request = output / "account.key", output / "account.csr"
        if key.exists():
            raise NodeOverlayError(
                f"{OVERLAY_ID}: {key} already exists; it is not replaced"
            )
        previous = os.umask(0o077)
        try:
            subprocess.run(
                [
                    "openssl",
                    "req",
                    "-new",
                    "-newkey",
                    "ec",
                    "-pkeyopt",
                    "ec_paramgen_curve:prime256v1",
                    # LibreSSL writes the curve's parameters out in full otherwise, which the cluster's signer refuses.
                    "-pkeyopt",
                    "ec_param_enc:named_curve",
                    "-nodes",
                    "-subj",
                    f"/CN={settings.account_name}",
                    "-keyout",
                    str(key),
                    "-out",
                    str(request),
                ],
                check=True,
                capture_output=True,
            )
        finally:
            os.umask(previous)
        signing = {
            "apiVersion": "certificates.k8s.io/v1",
            "kind": "CertificateSigningRequest",
            "metadata": {"name": f"{settings.account_name}-{settings.namespace}"},
            "spec": {
                "request": base64.b64encode(request.read_bytes()).decode(),
                "signerName": "kubernetes.io/kube-apiserver-client",
                "expirationSeconds": settings.account_certificate_seconds,
                "usages": ["client auth"],
            },
        }
        rendered = _write(output / "account_csr.yaml", yaml.safe_dump(signing))
        return (str(key), str(request), rendered)

    def _kubeconfig(
        self,
        settings: ModelConcordBridgeSettings,
        output: Path,
        request: ModelConcordBridgeRequest,
    ) -> tuple[str, ...]:
        if not (
            request.certificate and request.certificate_authority and request.server
        ):
            raise NodeOverlayError(
                f"{OVERLAY_ID}: account-kubeconfig needs certificate, certificate_authority and server"
            )
        name = settings.account_name
        document = {
            "apiVersion": "v1",
            "kind": "Config",
            "clusters": [
                {
                    "name": name,
                    "cluster": {
                        "server": request.server,
                        "certificate-authority": str(
                            Path(request.certificate_authority).resolve()
                        ),
                    },
                }
            ],
            "users": [
                {
                    "name": name,
                    "user": {
                        "client-certificate": str(Path(request.certificate).resolve()),
                        "client-key": str(output / "account.key"),
                    },
                }
            ],
            "contexts": [
                {
                    "name": name,
                    "context": {
                        "cluster": name,
                        "user": name,
                        "namespace": settings.namespace,
                    },
                }
            ],
            "current-context": name,
        }
        return (_write(output / "kubeconfig", yaml.safe_dump(document)),)
