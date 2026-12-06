# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Authenticated owner-only Unix control channel for the local form."""

from __future__ import annotations

import contextlib
import errno
import hashlib
import hmac
import json
import os
import secrets
import socket
import stat
import sys
import threading
from pathlib import Path
from typing import TYPE_CHECKING

from omnimarket.nodes.node_agent_performance_review_store_effect.sqlite_store.private_files import (
    ensure_private_directory,
)

if TYPE_CHECKING:
    from uvicorn import Server

    from omnimarket.nodes.node_agent_performance_review_form_effect.runtime_agent_performance_review_local import (
        Settings,
    )


def control_socket_path(settings: Settings) -> Path:
    """Return a short deterministic canonical path suitable for sandbox policy."""
    digest = hashlib.sha256(str(settings.store.data_dir).encode()).hexdigest()[:24]
    base = Path("/private/tmp") if sys.platform == "darwin" else Path("/tmp")
    return base / f"onex-apr-{os.geteuid()}" / f"{digest}.sock"


def _proof(key: bytes, nonce: str, pid: int, port: int, startup: str) -> str:
    message = f"apr-control-v2:{nonce}:{pid}:{port}:{startup}:denied".encode("ascii")
    return hmac.digest(key, message, "sha256").hex()


def _request_proof(key: bytes, nonce: str, operation: str) -> str:
    return hmac.digest(
        key, f"apr-request-v2:{operation}:{nonce}".encode("ascii"), "sha256"
    ).hex()


def identify(
    settings: Settings, key: bytes, timeout: float, *, operation: str = "status"
) -> int | None:
    path = control_socket_path(settings)
    try:
        directory = path.parent.lstat()
        info = path.lstat()
        if (
            not stat.S_ISDIR(directory.st_mode)
            or directory.st_uid != os.geteuid()
            or stat.S_IMODE(directory.st_mode) != 0o700
            or not stat.S_ISSOCK(info.st_mode)
            or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o600
        ):
            return None
        nonce = secrets.token_hex(24)
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(timeout)
            client.connect(str(path))
            client.sendall(
                json.dumps(
                    {
                        "nonce": nonce,
                        "operation": operation,
                        "proof": _request_proof(key, nonce, operation),
                    }
                ).encode()
                + b"\n"
            )
            with client.makefile("rb") as stream:
                data = json.loads(stream.readline(4096))
        pid = data["pid"]
        if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 1:
            return None
        startup = data["startup_nonce"]
        if data["version"] != 2 or data["guard"] != "denied":
            return None
        if (
            not isinstance(startup, str)
            or len(startup) != 48
            or any(c not in "0123456789abcdef" for c in startup)
        ):
            return None
        if not hmac.compare_digest(
            data["proof"], _proof(key, nonce, pid, settings.form.port, startup)
        ):
            return None
        return pid
    except (OSError, ValueError, TypeError, KeyError):
        return None


def start_control(
    server: Server, settings: Settings, key: bytes, ready: threading.Event
) -> tuple[threading.Event, threading.Thread]:
    """Begin serving identity only after the review server has bound its port."""
    stop = threading.Event()
    path = control_socket_path(settings)

    def run() -> None:
        while not server.started and not stop.wait(0.02):
            pass
        if stop.is_set():
            return
        # Test this daemon's active listener before accepting requests or exposing IPC.
        # The kernel must deny an outbound connect even to our own bound port.
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.settimeout(1.0)
            denied = probe.connect_ex(
                (settings.form.bind_host, settings.form.port)
            ) in (errno.EPERM, errno.EACCES)
        if not denied:
            server.should_exit = True
            return
        startup = secrets.token_hex(24)
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            listener.bind(str(path))
            os.chmod(path, 0o600, follow_symlinks=False)
            listener.listen(8)
            listener.settimeout(0.2)
            ready.set()
            while not stop.is_set():
                try:
                    connection, _ = listener.accept()
                except TimeoutError:
                    continue
                with connection:
                    connection.settimeout(1.0)
                    try:
                        with connection.makefile("rb") as stream:
                            request = json.loads(stream.readline(1024))
                        nonce = request["nonce"]
                        operation = request["operation"]
                        if (
                            not isinstance(nonce, str)
                            or len(nonce) != 48
                            or any(c not in "0123456789abcdef" for c in nonce)
                            or operation not in ("status", "stop")
                            or not hmac.compare_digest(
                                request["proof"], _request_proof(key, nonce, operation)
                            )
                        ):
                            continue
                        pid = os.getpid()
                        connection.sendall(
                            json.dumps(
                                {
                                    "pid": pid,
                                    "version": 2,
                                    "guard": "denied",
                                    "startup_nonce": startup,
                                    "proof": _proof(
                                        key, nonce, pid, settings.form.port, startup
                                    ),
                                }
                            ).encode()
                            + b"\n"
                        )
                        if operation == "stop":
                            server.should_exit = True
                    except (OSError, UnicodeError, ValueError, KeyError, TypeError):
                        continue
        finally:
            listener.close()
            with contextlib.suppress(FileNotFoundError):
                path.unlink()

    thread = threading.Thread(target=run, daemon=True, name="apr-control")
    thread.start()
    return stop, thread


def prepare_control(settings: Settings) -> None:
    """Remove a stale socket only while the caller holds the lifecycle lock."""
    path = control_socket_path(settings)
    ensure_private_directory(path.parent)
    try:
        info = path.lstat()
        if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.geteuid():
            raise ValueError("Invalid control socket")
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
            probe.settimeout(0.2)
            try:
                probe.connect(str(path))
            except OSError as error:
                if error.errno != errno.ECONNREFUSED:
                    raise
            else:
                raise ValueError("Control socket already in use")
        path.unlink()
    except FileNotFoundError:
        pass
