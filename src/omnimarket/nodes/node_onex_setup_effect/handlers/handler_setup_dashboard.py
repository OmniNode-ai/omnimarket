# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Manage the existing dashboard CLI, its canonical pages, reads and auth.

No web server or projection query is implemented here. Startup's one-time token
is consumed from a pipe and stored through the canonical credential API.
"""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import os
import secrets
import select
import signal
import stat
import subprocess
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlencode, urlsplit

import httpx
from omnibase_core.cli.cli_user_config import user_config_path
from pydantic import SecretStr

from omnimarket.enums.enum_dashboard_start_fault import (
    DASHBOARD_FAULT_PREFIX,
    UPDATING_LOCAL_DATA,
    EnumDashboardStartFault,
)
from omnimarket.handlers.onex_launcher import onex_argv
from omnimarket.inference.local_byok_credential_adapter import LocalByokCredentialStore
from omnimarket.local_deployment.tenant_identity import (
    mint_local_tenant_identity,
    read_local_tenant_identity,
)
from omnimarket.nodes.node_onex_setup_effect.dashboard_updating import (
    UPDATING_MARKER,
)
from omnimarket.nodes.node_onex_setup_effect.handlers.setup_contract_values import (
    loopback_url,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_setup_dashboard_process import (
    ModelSetupDashboardProcess,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_setup_observation import (
    ModelSetupObservation,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_setup_plan import (
    ModelSetupPlan,
)

_PS = Path("/bin/ps")
_PROC = Path("/proc")


def _proc_stamp(pid: int) -> str | None:
    """Start tick and command name from ``/proc``, for a Linux image without ``ps``."""
    try:
        raw = (_PROC / str(pid) / "stat").read_text(errors="replace")
    except OSError:
        return None
    # "<pid> (<comm>) <state> ...": comm may hold spaces; starttime is field 22.
    comm = raw[raw.find("(") + 1 : raw.rfind(")")]
    fields = raw[raw.rfind(")") + 1 :].split()
    return f"{fields[19]} {comm}" if len(fields) > 19 else None


def _stamp(pid: int) -> str | None:
    """Identify one process start, so a reused pid is never taken for ours."""
    if not _PS.exists():
        return _proc_stamp(pid)
    result = subprocess.run(
        [str(_PS), "-p", str(pid), "-o", "lstart=", "-o", "comm="],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    if result.returncode:
        return None
    return result.stdout.strip() or None


#: How long a start waits for a store written by an earlier build to upgrade.
UPGRADE_SECONDS = 600.0
#: How long a start with no upgrade waits for the address.
_ADDRESS_SECONDS = 180.0


def _log_start_cause(home: Path, cause: str) -> None:
    """The cause, as a plain line in the dashboard log (A23 item 32)."""
    from omnimarket.nodes.node_local_dashboard_serve_effect.handlers.handler_local_dashboard_serve import (
        open_dashboard_log,
    )

    with contextlib.suppress(OSError), os.fdopen(open_dashboard_log(home), "a") as log:
        log.write(f"onex: the dashboard started but did not answer: {cause}\n")


class DashboardStartError(RuntimeError):
    """A start that failed on one named fault (OMN-26620 AC37)."""

    def __init__(
        self, fault: EnumDashboardStartFault, cause: str | None = None
    ) -> None:
        super().__init__(fault.said(cause))
        self.fault = fault
        self.cause = cause

    @property
    def sentence(self) -> str:
        """What a person reads: the fault, with its cause when one is known."""
        return self.fault.said(self.cause)


def mint_dashboard_token() -> SecretStr:
    """A fresh random token for one start of the dashboard (OMN-19916)."""
    return SecretStr(secrets.token_urlsafe(32))


class HandlerSetupDashboard:
    """Authenticated native dashboard lifecycle with owned-PID verification."""

    name = "dashboard"

    def __init__(
        self,
        *,
        onex_home: Path | None = None,
        store: LocalByokCredentialStore | None = None,
    ) -> None:
        self._home = onex_home or user_config_path().parent
        self._state = self._home / "dashboard.json"
        self._store = store or LocalByokCredentialStore()
        #: Told when a start finds the local store needs upgrading.
        self.on_updating: Callable[[], None] | None = None

    def _read(self) -> ModelSetupDashboardProcess | None:
        try:
            fd = os.open(self._state, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return None
        with os.fdopen(fd, "rb") as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > 65536:
                raise ValueError("Invalid dashboard process metadata")
            return ModelSetupDashboardProcess.model_validate_json(source.read(65537))

    def _write(self, value: ModelSetupDashboardProcess) -> None:
        fd, name = tempfile.mkstemp(prefix=".dashboard-", dir=self._home)
        temporary = Path(name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as target:
                target.write(value.model_dump_json() + "\n")
                target.flush()
                os.fsync(target.fileno())
            os.replace(temporary, self._state)
        finally:
            temporary.unlink(missing_ok=True)

    def _ready(self, record: ModelSetupDashboardProcess) -> bool:
        """Ours, alive, answering for this tenant, and serving what this onex needs.

        That is this onex's dashboard protocol and the dashboard pages installed
        with it; a server from an older onex, or with older pages, is replaced.
        """
        from omnimarket.nodes.node_local_dashboard_serve_effect.bundle import (
            DashboardBundleError,
            load_pin,
        )
        from omnimarket.nodes.node_local_dashboard_serve_effect.handlers.handler_local_dashboard_serve import (
            DASHBOARD_PROTOCOL,
        )

        try:
            pages: str | None = load_pin().version
        except DashboardBundleError:
            pages = None  # no installed pin to compare: the protocol decides

        identity = read_local_tenant_identity(db_path=self._store.db_path)
        if identity is None or str(identity.tenant_uuid) != record.tenant_id:
            return False
        if _stamp(record.pid) != record.process_stamp:
            return False
        token = asyncio.run(self._store.get_secret(record.credential_ref))
        if not token:
            return False
        try:
            with httpx.Client(
                timeout=3, trust_env=False, follow_redirects=False
            ) as client:
                response = client.get(
                    record.url + "/projections",
                    headers={"authorization": "Bearer " + token},
                )
        except httpx.TimeoutException:
            return False
        if response.status_code != 200:
            return False
        answer = response.json()
        return (
            isinstance(answer, dict)
            and answer.get("tenant") == record.tenant_id
            and answer.get("dashboard_protocol") == DASHBOARD_PROTOCOL
            and (pages is None or answer.get("dashboard_pages") == pages)
        )

    def _why_silent(self, record: ModelSetupDashboardProcess, token: str) -> str:
        """Why a started server did not answer, in plain words, from one more look."""
        port = urlsplit(record.url).port
        try:
            with httpx.Client(
                timeout=3, trust_env=False, follow_redirects=False
            ) as client:
                response = client.get(
                    record.url + "/projections",
                    headers={"authorization": "Bearer " + token},
                )
        except httpx.ConnectError:
            return f"nothing is listening on port {port}"
        except httpx.HTTPError:
            return "it took too long to answer"
        if response.status_code in (401, 403):
            return "it did not accept this start"
        if response.status_code != 200:
            return f"another program answers on port {port}"
        return "it is an older onex dashboard"

    def running_url(self) -> str | None:
        """The address of onex's dashboard when it runs and answers, else None
        (the /doctor row, A23 item 25)."""
        record = self._read()
        return record.url if record is not None and self._ready(record) else None

    def observe(self, plan: ModelSetupPlan) -> ModelSetupObservation:
        try:
            record = self._read()
            if record is not None and self._ready(record):
                return ModelSetupObservation(
                    step=self.name,
                    status="success",
                    evidence={
                        "url": record.url,
                        "pid": str(record.pid),
                        "credential_ref": record.credential_ref,
                    },
                )
            return ModelSetupObservation(
                step=self.name,
                status="unavailable",
                fix="Start the authenticated local dashboard with onex dashboard start.",
            )
        except (OSError, ValueError, httpx.HTTPError, subprocess.SubprocessError):
            return ModelSetupObservation(
                step=self.name,
                status="failure",
                fix="Check the dashboard process record, pinned bundle and credential-store access before retrying.",
            )

    def open_address(
        self, correlation_id: str | None = None
    ) -> tuple[str, SecretStr] | None:
        """The running dashboard's address, and the same with a code to open it once.

        With ``correlation_id`` the address is that run's Workflow page, and the
        one-time open redirects there.

        Never the token: the browser's command line can be read by every user of
        this machine. None when it is not running. A running one started by an
        older onex is replaced once first; raises when the replacement is still
        not current, or gives no code.
        """
        record = self._read()
        if record is None:
            return None
        if not self._ready(record):
            if _stamp(record.pid) != record.process_stamp:
                return None  # not running: nothing to replace
            self.start()
            record = self._read()
            if record is None or not self._ready(record):
                raise RuntimeError(
                    "The local dashboard was started again but still does not "
                    "serve this onex"
                )
        token = asyncio.run(self._store.get_secret(record.credential_ref)) or ""
        with httpx.Client(timeout=3, trust_env=False, follow_redirects=False) as client:
            answer = client.post(
                record.url + "/local-open", headers={"authorization": "Bearer " + token}
            )
        found = answer.json() if answer.status_code == 200 else None
        code = found.get("code") if isinstance(found, dict) else None
        if not isinstance(code, str) or not code:
            raise RuntimeError("The local dashboard gave no code to open it with")
        shown, query = record.url, {"open": code}
        if correlation_id is not None:
            run = {"correlation_id": correlation_id}
            shown = f"{record.url}/workflow?{urlencode(run)}"
            query.update(run)
        return shown, SecretStr(f"{record.url}/?{urlencode(query)}")

    def handle(self, plan: ModelSetupPlan) -> ModelSetupObservation:
        if plan.action != "verify":
            self.apply(plan)
        return self.observe(plan)

    def _stop_record(self, record: ModelSetupDashboardProcess) -> None:
        if _stamp(record.pid) != record.process_stamp:
            return
        os.kill(record.pid, signal.SIGTERM)
        deadline = time.monotonic() + 10
        while (
            time.monotonic() < deadline and _stamp(record.pid) == record.process_stamp
        ):
            time.sleep(0.05)
        if _stamp(record.pid) == record.process_stamp:
            raise RuntimeError(
                "The owned dashboard has not stopped; no replacement was started"
            )

    def stop(self) -> bool:
        """Stop the recorded dashboard, started or run by hand; whether one ran."""
        record = self._read()
        if record is None or _stamp(record.pid) != record.process_stamp:
            return False
        self._stop_record(record)
        return True

    def record_foreground(self, port: int, token: SecretStr) -> None:
        """Record the dashboard this process serves, unless one already answers."""
        self._home.mkdir(mode=0o700, parents=True, exist_ok=True)
        existing = self._read()
        if existing is not None:
            with contextlib.suppress(httpx.HTTPError):
                if self._ready(existing):
                    return
        identity = read_local_tenant_identity(db_path=self._store.db_path)
        stamp = _stamp(os.getpid())
        if identity is None or stamp is None:
            return
        reference = "setup.dashboard.session"
        asyncio.run(self._store.set_secret(reference, token.get_secret_value()))
        self._write(
            ModelSetupDashboardProcess(
                pid=os.getpid(),
                process_stamp=stamp,
                url=loopback_url(port),
                credential_ref=reference,
                tenant_id=str(identity.tenant_uuid),
            )
        )

    def apply(self, plan: ModelSetupPlan) -> None:
        self.start()

    def start(self) -> bool:
        """Serve a current dashboard: keep a ready one, replace any other we own.

        False when one was already running and no server was started.
        """
        self._home.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(
            self._home / "dashboard.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600
        )
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise DashboardStartError(EnumDashboardStartFault.BUSY) from exc
            existing = self._read()
            if existing is not None:
                try:
                    if self._ready(existing):
                        return False
                except httpx.HTTPError:
                    pass  # not answering yet counts as not ready: stop the old record and serve again
                self._stop_record(existing)
            identity = read_local_tenant_identity(db_path=self._store.db_path)
            if identity is None:
                # OMN-25070: a new install has signed in but run no delegation yet,
                # so nothing has minted this install's identity. Mint it here, as
                # onex setup does (idempotent), rather than refusing a new user.
                identity = mint_local_tenant_identity(db_path=self._store.db_path)
            reference = "setup.dashboard.session"
            token = mint_dashboard_token().get_secret_value()
            asyncio.run(self._store.set_secret(reference, token))
            token_path = self._home / "dashboard.token"
            # A file already there (left by a killed start, or created wider)
            # is removed, so the token only ever lands in a file this call
            # created at 0o600.
            token_path.unlink(missing_ok=True)
            token_fd = os.open(
                token_path,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o600,
            )
            with os.fdopen(token_fd, "w", encoding="utf-8") as token_file:
                token_file.write(token)
            environment = os.environ.copy()
            for name in tuple(environment):
                if (
                    name == "OMNI_HOME"
                    or name.startswith(("OMNIBASE_", "BIFROST_", "KAFKA_", "POSTGRES_"))
                    or name
                    in (
                        "ONEX_CONTRACTS_DIR",
                        "ONEX_CONFIG_DIR",
                        "PYTHONPATH",
                        "ONEX_TENANT_ID",
                        "ONEX_TENANT_SLUG",
                        "DELEGATION_ROUTING_OVERLAY_PATH",
                        "DELEGATION_ROUTING_TIERS_PATH",
                    )
                ):
                    environment.pop(name)
            # Names this start's token file (a path, not the token); the server
            # reads it once and deletes it.
            environment["ONEX_DASHBOARD_TOKEN_FILE"] = str(token_path)
            from omnimarket.nodes.node_local_dashboard_serve_effect.handlers.handler_local_dashboard_serve import (
                open_dashboard_log,
            )

            log = open_dashboard_log(self._home)
            process = subprocess.Popen(
                [
                    *onex_argv(),
                    "dashboard",
                ],
                cwd=Path.home(),
                env=environment,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=log,
                # Unbuffered, so no line waits unseen behind the one just read.
                bufsize=0,
                start_new_session=True,
            )
            os.close(log)
            marker = self._home / UPDATING_MARKER
            try:
                assert process.stdout is not None
                deadline = time.monotonic() + _ADDRESS_SECONDS
                upgrading = False
                while time.monotonic() < deadline:
                    readable, _, _ = select.select([process.stdout], [], [], 0.2)
                    if not readable:
                        if process.poll() is not None:
                            raise DashboardStartError(EnumDashboardStartFault.STOPPED)
                        continue
                    line = process.stdout.readline(4097)
                    if not line:
                        raise DashboardStartError(EnumDashboardStartFault.STOPPED)
                    if len(line) > 4096:
                        raise ValueError("Invalid dashboard startup output")
                    said = line.decode(errors="replace").strip()
                    if said == UPDATING_LOCAL_DATA:
                        upgrading = True
                        deadline = time.monotonic() + UPGRADE_SECONDS
                        marker.write_text(f"{os.getpid()}\n")
                        if self.on_updating is not None:
                            self.on_updating()
                        continue
                    if said.startswith(DASHBOARD_FAULT_PREFIX):
                        fault, _, cause = said.removeprefix(
                            DASHBOARD_FAULT_PREFIX
                        ).partition(": ")
                        raise DashboardStartError(
                            EnumDashboardStartFault(fault), cause or None
                        )
                    prefix = b"onex dashboard: "
                    if not line.startswith(prefix):
                        continue
                    start = urlsplit(
                        line[len(prefix) :].split(b" ", 1)[0].decode().strip()
                    )
                    stamp = _stamp(process.pid)
                    if (
                        start.scheme != "http"
                        or start.hostname != "127.0.0.1"
                        or not start.port
                        or not stamp
                    ):
                        raise ValueError("Invalid dashboard startup binding")
                    record = ModelSetupDashboardProcess(
                        pid=process.pid,
                        process_stamp=stamp,
                        url=loopback_url(start.port),
                        credential_ref=reference,
                        tenant_id=str(identity.tenant_uuid),
                    )
                    # The address is said once it answers: this only confirms it.
                    ready_deadline = time.monotonic() + 15
                    while time.monotonic() < ready_deadline:
                        try:
                            if self._ready(record):
                                self._write(record)
                                return True
                        except httpx.TransportError:
                            pass  # still starting: retry until the readiness deadline
                        time.sleep(0.1)
                    cause = self._why_silent(record, token)
                    _log_start_cause(self._home, cause)
                    raise DashboardStartError(EnumDashboardStartFault.SILENT, cause)
                if upgrading:
                    raise DashboardStartError(
                        EnumDashboardStartFault.UPGRADE_UNFINISHED
                    )
                cause = "it printed no address in 3 minutes"
                _log_start_cause(self._home, cause)
                raise DashboardStartError(EnumDashboardStartFault.SILENT, cause)
            except BaseException:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=5)
                raise
            finally:
                if process.stdout is not None:
                    process.stdout.close()
                with contextlib.suppress(OSError):
                    token_path.unlink(missing_ok=True)
                marker.unlink(missing_ok=True)
        finally:
            os.close(fd)
