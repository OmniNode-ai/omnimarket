# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One tick in a process of its own, with the CLI's own print or transport callback and no outside I/O (OMN-28247).

``python -m ...join_driver <request.json> <result.json>``. Mode ``dry`` runs ``tick --dry-run``; mode ``send`` runs
``tick`` against an inert broker and a recorder in place of the Kafka producer; mode ``timer`` calls the timer's tick
module. Every network connect is refused; the scratch database is reached over its unix socket by libpq.
"""

from __future__ import annotations

import io
import json
import socket
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any

import aiokafka
import pytest
from pydantic import SecretStr

from omnimarket.models.bus_binding.model_node_broker import ModelNodeBroker
from omnimarket.nodes.node_capture_silence_watch_effect import __main__ as cli
from omnimarket.nodes.node_capture_silence_watch_effect import (
    runtime_capture_silence_watch_tick as timer,
)
from omnimarket.nodes.node_capture_silence_watch_effect.handlers import (
    handler_capture_silence_watch as handler_module,
)
from tests.nodes.node_capture_silence_watch_effect.support import (
    NOW,
    Store,
    use_channel,
    use_lane_store,
    use_store,
)


def main() -> int:
    request = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    mode = request["mode"]
    patch = pytest.MonkeyPatch()
    seen: dict[str, Any] = {
        "resolutions": 0,
        "producers": 0,
        "sends": [],
        "connects": 0,
    }

    def refuse_connect(*_args: Any, **_kwargs: Any) -> Any:
        seen["connects"] += 1
        raise OSError("external I/O is denied")

    patch.setattr(socket.socket, "connect", refuse_connect)
    patch.setattr(socket.socket, "connect_ex", refuse_connect)
    patch.setattr(socket, "getaddrinfo", refuse_connect)

    class Recorder:
        def __init__(self, **_kwargs: Any) -> None:
            seen["producers"] += 1

        async def start(self) -> None:
            return None

        async def send_and_wait(self, topic: str, payload: bytes) -> None:
            seen["sends"].append([topic, json.loads(payload)])

        async def stop(self) -> None:
            return None

    def resolve(_node: str) -> ModelNodeBroker:
        seen["resolutions"] += 1
        if mode == "dry":
            raise AssertionError("a dry run resolved a broker")
        return ModelNodeBroker(
            kind="kafka",
            lane="dev",
            bootstrap_servers="recorder.invalid:9092",
            security_protocol="SASL_PLAINTEXT",
            sasl_mechanism="PLAIN",
            sasl_username="inert",
            sasl_password=SecretStr("inert"),
        )

    patch.setattr(aiokafka, "AIOKafkaProducer", Recorder)
    patch.setattr(cli, "resolve_dialable_broker", resolve)

    def build_handler(
        *, event_publisher: Any, host: str
    ) -> handler_module.HandlerCaptureSilenceWatch:
        # the CLI's own callback stays; only the clock is fixed
        return handler_module.HandlerCaptureSilenceWatch(
            event_publisher=event_publisher, clock=lambda: NOW.timestamp(), host=host
        )

    patch.setattr(cli, "build_handler", build_handler)
    stored = Store(request["listed"], mode=request["store_mode"])
    if request["store_mode"] == "lane":
        use_lane_store(patch, stored)
    else:
        use_store(patch, stored)
    use_channel(patch)
    patch.setenv("OMNINODE_INTERNAL_DB_URL", request["dsn"])
    out, err = io.StringIO(), io.StringIO()
    result_path = Path(sys.argv[2])
    state_dir = result_path.parent / "state"
    with redirect_stdout(out), redirect_stderr(err):
        if mode == "timer":
            code = timer.main(
                ["--omni-home", str(result_path.parent), "--state-dir", str(state_dir)]
            )
        else:
            code = cli.main(["tick", "--dry-run"] if mode == "dry" else ["tick"])
    seen.update(
        source=cli.__file__, code=code, stdout=out.getvalue(), stderr=err.getvalue()
    )
    if mode == "timer":
        seen["last_run"] = json.loads((state_dir / "last-run.json").read_text())
    result_path.write_text(json.dumps(seen), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
