# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The omnidash host node's schedule, host rows, update command, status file and results.

The node hosts omnidash on a lab host from the dashboard repository's own scripts and keeps it on the
newest remote branch. Every host fact (ssh target, bind address, port, repository URL, build root, node
version, poll interval, status path, bus lane) is a deployment fact: the node overlay
(``<root>/node_omnidash_host_effect/overlay.yaml``) supplies it and the package ships none. The node
contract's ``schedule`` block owns only the non-host defaults, among them the poll interval.
"""

import hashlib
import re
from typing import Annotated, Literal

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

NonEmptyStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
UnitName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")]
Sha = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{40}$")]

UpdateOutcome = Literal[
    "switched",
    "unchanged",
    "refused-build",
    "refused-health",
    "refused-already",
    "no-branches",
    "poll-failed",
]


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ModelOmnidashHostSchedule(_Frozen):
    """The contract's ``schedule`` block: non-host defaults of the service and its updater."""

    service_unit: UnitName
    updater_unit: UnitName
    # Seconds between two polls of the repository origin; the overlay row may override it per host.
    poll_interval_seconds: int = Field(gt=0)
    # Delay between the timer being enabled and the first poll.
    first_run_delay_seconds: int = Field(gt=0)
    build_timeout_seconds: int = Field(gt=0)
    health_timeout_seconds: int = Field(gt=0)
    health_path: NonEmptyStr
    # Old builds kept beside the one being served and its predecessor.
    keep_builds: int = Field(ge=0)
    mirror_directory: NonEmptyStr
    current_link: NonEmptyStr
    # Serve mode: the server entry run by the build's own runner (relative to the build directory).
    serve_runner: NonEmptyStr = "node_modules/.bin/tsx"
    serve_entry: NonEmptyStr = "server/index.ts"
    # Serve mode: the route that answers 200 with no sign-in (the page at ``/`` answers 401 to a probe).
    serve_health_path: NonEmptyStr = "/api/health-probe"
    schedulers: dict[Literal["systemd-user"], NonEmptyStr] = Field(min_length=1)
    # Serve mode, OMN-27050: a row that declares ``store_names`` starts the server entry through the host store reader
    # (omnibase_infra runtime_host_store_env.py), which signs in with the host's bootstrap identity file and reads each
    # name from the settings store folder before it starts the program. ``store_reader`` is relative to the row's
    # ``registry_root``; ``store_identity_file`` is relative to the unit's home. The contract holds every value.
    store_reader: str = ""
    store_interpreter: str = ""
    store_identity_file: str = ""
    store_folder: str = ""
    store_timeout_seconds: int = Field(default=0, ge=0)


class ModelOmnidashHostRow(_Frozen):
    """One host that serves omnidash; every field is a deployment fact."""

    name: NonEmptyStr
    scheduler: Literal["systemd-user"] = "systemd-user"
    ssh_target: NonEmptyStr
    # The address the service binds to: the host's tailnet address, never a wildcard.
    bind_address: NonEmptyStr
    port: int = Field(gt=0, lt=65536)
    # A free port the candidate instance of a build is health-checked on before any switch.
    scratch_port: int = Field(gt=0, lt=65536)
    # Where the page answers; its host name is the name the dev server must accept.
    serve_url: NonEmptyStr
    repo_url: NonEmptyStr
    build_root: NonEmptyStr
    node_version: Annotated[str, StringConstraints(pattern=r"^\d+\.\d+\.\d+$")]
    # Absolute directory the pinned node distribution is unpacked under (user space).
    tools_root: NonEmptyStr
    # Base URL of the node distribution mirror the pinned node is downloaded from.
    node_dist_base: NonEmptyStr
    status_path: NonEmptyStr
    bus_lane: NonEmptyStr
    # The lane's projection API origin and the tenant the dashboard reads as.
    projection_api_url: NonEmptyStr
    projection_tenant_id: NonEmptyStr
    poll_interval_seconds: int | None = Field(default=None, gt=0)
    # Directory holding the omnimarket ``src`` the updater runs; empty means the dispatch venv's own.
    omnimarket_src: str = ""
    # Dispatch venv interpreter the updater unit runs with.
    python: NonEmptyStr
    # ``dev`` runs the dashboard's Vite dev server; ``serve`` pins ``serve_ref`` and runs the server entry.
    mode: Literal["dev", "serve"] = "dev"
    # The service unit this row owns; empty means the contract's ``service_unit``. A row names the unit a
    # hand-made setup already uses so the install rewrites that unit rather than starting a second one.
    service_unit: Annotated[
        str, StringConstraints(pattern=r"^([A-Za-z0-9][A-Za-z0-9_.-]*)?$")
    ] = ""
    # Serve mode: the commit or branch the host serves (a full or abbreviated commit, or a branch name).
    serve_ref: str = ""
    # Serve mode: absolute env files the unit reads, in order (a later file wins); never read by the node's output.
    env_files: tuple[NonEmptyStr, ...] = ()
    # Serve mode: non-secret variables the node writes to its own env file, which the unit reads after every
    # ``env_files`` entry, so a declared value wins over a stale hand-made file. Secrets stay in the store.
    env: dict[str, str] = Field(default_factory=dict)
    # Serve mode: where the dashboard reads its Keycloak client secret, ``store:NAME`` (the settings store) or
    # ``env:NAME``; the node writes this reference to the build's contract.local.yaml, never a value.
    keycloak_client_secret_ref: str = ""
    # Serve mode (OMN-27050): the names the dashboard reads from the settings store at start, one store key each,
    # ``<HOST>_OMNIDASH_<NAME>`` under the folder (``HOST`` is this row's name upper-cased). A row that declares
    # names carries no ``env_files`` and no ``env``: the unit has no EnvironmentFile line and starts nothing when a name
    # is unanswered. Only names are declared here, never a value.
    store_names: tuple[str, ...] = ()
    # Serve mode: the registry root the store reader is found under; required with ``store_names``.
    registry_root: str = ""
    # The settings store the updater reads this overlay from first (OMN-28085, parent OMN-24239). A process that declares a
    # store reads its settings there before any file, so the updater unit declares it: ``settings_bootstrap_file`` is the
    # bootstrap intake file (names and addresses, never a secret) the unit reads as an environment file, and
    # ``store_env_command`` is the command words (executable first) the unit runs the updater under, which put the store
    # login's secret in the updater's environment for that one run. Both empty leaves the updater on the overlay file.
    settings_bootstrap_file: str = ""
    store_env_command: tuple[NonEmptyStr, ...] = ()

    @model_validator(mode="after")
    def _store_fields(self) -> "ModelOmnidashHostRow":
        if self.settings_bootstrap_file and not self.settings_bootstrap_file.startswith(
            "/"
        ):
            raise ValueError(
                f"settings bootstrap file {self.settings_bootstrap_file!r} is not an absolute path"
            )
        if bool(self.settings_bootstrap_file) != bool(self.store_env_command):
            raise ValueError(
                "settings_bootstrap_file and store_env_command are declared together or not at all"
            )
        return self

    @model_validator(mode="after")
    def _serve_fields(self) -> "ModelOmnidashHostRow":
        if self.mode == "serve":
            if not self.serve_ref.strip():
                raise ValueError("serve mode needs a serve_ref")
            for path in self.env_files:
                if not path.startswith("/"):
                    raise ValueError(f"env file {path!r} is not an absolute path")
            for name, value in self.env.items():
                if name in _STORE_PATH_NAMES:
                    if not _STORE_PATH_VALUE.match(value):
                        raise ValueError(
                            f"declared env {name!r} is a store path and takes an absolute path"
                        )
                elif not _ENV_NAME.match(name) or _SECRET_NAME.search(name):
                    raise ValueError(
                        f"declared env name {name!r} is malformed or names a secret"
                    )
                if "\n" in value or "\r" in value:
                    raise ValueError(f"declared env value of {name!r} spans lines")
            if self.store_names:
                if self.env_files or self.env:
                    raise ValueError(
                        "store_names replace env_files and env: a unit reading the store carries no env file"
                    )
                if not self.registry_root.startswith("/"):
                    raise ValueError(
                        "store_names need registry_root, an absolute path the store reader is found under"
                    )
                if len(set(self.store_names)) != len(self.store_names):
                    raise ValueError("store_names names a setting twice")
                for name in self.store_names:
                    if not _ENV_NAME.match(name):
                        raise ValueError(f"store name {name!r} is malformed")
                    if name == "PORT":
                        raise ValueError(
                            "store name 'PORT' is the row's port, which a store value would override"
                        )
            if self.keycloak_client_secret_ref and not _SECRET_REF.match(
                self.keycloak_client_secret_ref
            ):
                raise ValueError(
                    f"secret ref {self.keycloak_client_secret_ref!r} is not store:NAME or env:NAME"
                )
        elif (
            self.serve_ref
            or self.env_files
            or self.env
            or self.keycloak_client_secret_ref
            or self.store_names
            or self.registry_root
        ):
            raise ValueError(
                "serve_ref, env_files, env, keycloak_client_secret_ref, store_names and registry_root belong to serve mode only"
            )
        return self


_ENV_NAME = re.compile(r"^[A-Z][A-Z0-9_]*$")
_SECRET_REF = re.compile(r"^(store|env):[A-Z][A-Z0-9_]*$")
# Names that contain a secret word yet hold a store location, not a secret; the value must be an absolute path.
_STORE_PATH_NAMES = frozenset({"OMNIDASH_SECRET_STORE_PATH"})
_STORE_PATH_VALUE = re.compile(r"^/[^\s]*$")
_SECRET_NAME = re.compile(r"SECRET|PASSWORD|TOKEN|DSN|_KEY|DB_URL|CREDENTIAL")


def declared_env_file_of(row: "ModelOmnidashHostRow") -> str:
    """The env file the node writes for a serve row's declared ``env``; empty when the row declares none."""
    if not row.env:
        return ""
    return f"{row.build_root.rstrip('/')}/{row.service_unit or 'omnidash'}.declared.env"


def service_unit_of(
    row: "ModelOmnidashHostRow", schedule: ModelOmnidashHostSchedule
) -> str:
    """The service unit of a host row: its own name when the row declares one, else the contract's."""
    return row.service_unit or schedule.service_unit


class ModelOmnidashHostOverlay(_Frozen):
    """The node overlay: every host that serves omnidash."""

    hosts: Annotated[tuple[ModelOmnidashHostRow, ...], Field(min_length=1)]


class ModelOmnidashBranchTip(_Frozen):
    """One remote branch and the committer time of its tip."""

    branch: NonEmptyStr
    sha: Sha
    committed_at: int  # unix seconds


class ModelOmnidashRefusal(_Frozen):
    branch: NonEmptyStr
    sha: Sha
    reason: NonEmptyStr


class ModelOmnidashHostStatus(_Frozen):
    """The status file: what is served, when it was switched, and why the newest branch was refused."""

    served_branch: str | None = None
    served_sha: str | None = None
    served_committed_at: int | None = None
    switched_at: str | None = None
    last_poll_at: str | None = None
    last_result: str | None = None
    newest_branch: str | None = None
    newest_sha: str | None = None
    # Set when the newest branch was not switched to; the last good build keeps serving.
    refusal_reason: str | None = None
    refused_sha: str | None = None
    # Digest of the contract.local.yaml the served build was rendered from; a different rendering rebuilds the same sha.
    served_contract_digest: str | None = None


class ModelOmnidashHostUpdateCommand(_Frozen):
    """One updater tick for one host row."""

    host: ModelOmnidashHostRow
    schedule: ModelOmnidashHostSchedule
    # Serve exactly this commit instead of the newest branch tip (a starting state for a proof).
    pin_sha: Sha | None = None


class ModelOmnidashHostUpdateResult(_Frozen):
    outcome: UpdateOutcome
    status: ModelOmnidashHostStatus
    detail: str = ""


class ModelOmnidashHostInstallResult(_Frozen):
    """The outcome of a schedule verb: a process exit code, what to print and whether anything changed."""

    exit_code: int
    stdout: str = ""
    stderr: str = ""
    changed: bool = False


class _ContractLocalDumper(yaml.SafeDumper):
    """Writes an empty string double-quoted: the dashboard's line reader strips only double quotes, so '' would be read as two characters."""


def _represent_str(dumper: yaml.SafeDumper, data: str) -> yaml.ScalarNode:
    return dumper.represent_scalar(
        "tag:yaml.org,2002:str", data, style='"' if data == "" else None
    )


_ContractLocalDumper.add_representer(str, _represent_str)


def contract_local_text(host: ModelOmnidashHostRow) -> str:
    """The build's contract.local.yaml: the projection target (same-origin for a serve row with a declared bridge) and, when declared, the secret reference."""
    # A serve row that declares the server's own upstream (OMNIDASH_BRIDGE_URL) has the browser read the projection
    # through the dashboard's same-origin routes: an empty URL means same-origin, and the projection API sends no
    # CORS headers, so the absolute URL baked into the page is blocked in the browser.
    browser_url = (
        ""
        if host.mode == "serve" and "OMNIDASH_BRIDGE_URL" in host.env
        else host.projection_api_url
    )
    contract: dict[str, dict[str, str]] = {
        "data_source": {
            "url": browser_url,
            "projection_tenant_id": host.projection_tenant_id,
        }
    }
    if host.keycloak_client_secret_ref:
        contract["auth"] = {
            "keycloak_client_secret_ref": host.keycloak_client_secret_ref
        }
    return yaml.dump(contract, Dumper=_ContractLocalDumper, sort_keys=True)


def contract_digest(host: "ModelOmnidashHostRow") -> str:
    """Digest of the rendered contract.local.yaml: part of the key of a build, with the source sha."""
    return hashlib.sha256(contract_local_text(host).encode("utf-8")).hexdigest()
