# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A throwaway plaintext Redpanda broker for the piece 15 real-broker chains (OMN-22977).

Started only when a run asks for it, on a free loopback port, and removed afterwards. It serves a
runner whose Docker host is the machine the tests run on.
"""

from __future__ import annotations

import socket
import subprocess
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager

from tests.integration.customer_path.redpanda_sasl_harness import REDPANDA_IMAGE

READY_ATTEMPTS = 60
COMMAND_TIMEOUT_S = 300

Run = Callable[[list[str]], int]


def _run(argv: list[str]) -> int:
    return subprocess.run(argv, check=False, timeout=COMMAND_TIMEOUT_S).returncode


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@contextmanager
def throwaway_broker(
    run: Run = _run, sleep: Callable[[float], None] = time.sleep
) -> Iterator[str]:
    """Yield the bootstrap address of a broker that lives as long as the block."""
    name = f"piece15-redpanda-{uuid.uuid4().hex[:12]}"
    port = _free_port()
    started = run(
        [
            *("docker", "run", "--detach", "--rm", "--name", name),
            *("--cpus=1", "--memory=1536m", "-p", f"127.0.0.1:{port}:9092"),
            *(REDPANDA_IMAGE, "redpanda", "start", "--mode", "dev-container"),
            *("--smp", "1", "--memory", "1G", "--reserve-memory", "0M"),
            *("--kafka-addr", "0.0.0.0:9092"),
            *("--advertise-kafka-addr", f"127.0.0.1:{port}"),
        ]
    )
    if started != 0:
        raise RuntimeError(f"docker could not start {name}: exit {started}")
    try:
        probe = ["docker", "exec", name, "rpk", "cluster", "info"]
        for _ in range(READY_ATTEMPTS):
            if run([*probe, "-X", "brokers=127.0.0.1:9092"]) == 0:
                break
            sleep(1)
        else:
            raise RuntimeError(f"{name} was not ready after {READY_ATTEMPTS} attempts")
        yield f"127.0.0.1:{port}"
    finally:
        run(["docker", "stop", name])
