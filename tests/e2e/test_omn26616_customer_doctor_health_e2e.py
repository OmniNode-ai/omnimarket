# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC4 falsifier: on a set-up customer install, onex doctor and onex health exit 0.

The test builds a hermetic customer HOME (empty tmpdir), runs onex local init to
mint a tenant identity, writes a bifrost_overrides.yaml pointing at a tiny stub
HTTP server on 127.0.0.1 that answers /v1/models, and asserts both onex doctor
and onex health exit 0 with no raw 'Error: ' text in their output.

Positive control: the same environment with no local model configured must see
onex doctor exit 1 (the local-model check is UNHEALTHY).
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.integration

_HAS_DOCTOR_REGISTRY_EFFECT = (
    importlib.util.find_spec("omnibase_core.nodes.node_doctor_registry_effect")
    is not None
)

STUB_MODEL_ID = "stub-test-model"


class _StubModelsHandler(BaseHTTPRequestHandler):
    """Minimal OpenAI-compatible /v1/models stub."""

    def do_GET(self) -> None:
        if self.path.rstrip("/") == "/v1/models":
            body = json.dumps(
                {
                    "object": "list",
                    "data": [{"id": STUB_MODEL_ID, "object": "model"}],
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_error(404)

    def log_message(self, format: str, *args: object) -> None:
        pass


def _run_onex(
    args: list[str],
    home: Path,
    cli: str,
    timeout: int = 60,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [cli, *args],
        env={
            "HOME": str(home),
            "PATH": f"{Path(cli).parent}:/usr/bin:/bin",
            "LANG": "en_US.UTF-8",
        },
        capture_output=True,
        text=True,
        timeout=timeout,
    )


class TestCustomerDoctorHealthAC4:
    """AC4: on a working customer install, onex doctor and onex health exit 0."""

    @pytest.mark.skipif(
        not _HAS_DOCTOR_REGISTRY_EFFECT,
        reason="needs omnibase-core with node_doctor_registry_effect (core#2382)",
    )
    def test_doctor_and_health_exit_zero_with_local_model(self, tmp_path: Path) -> None:
        cli = str(Path(sys.executable).parent / "onex")
        home = tmp_path / "home"
        home.mkdir()

        server = ThreadingHTTPServer(("127.0.0.1", 0), _StubModelsHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            init_result = _run_onex(["local", "init"], home, cli)
            assert init_result.returncode == 0, (
                f"onex local init failed: {init_result.stdout}{init_result.stderr}"
            )

            overrides_dir = home / ".omninode" / "delegation"
            overrides_dir.mkdir(parents=True, exist_ok=True)
            overrides = {
                "backends": [
                    {
                        "backend_id": "local-url",
                        "endpoint_url": f"http://127.0.0.1:{port}/v1/chat/completions",
                        "model_name": STUB_MODEL_ID,
                        "provider": "local",
                        "tier": "local",
                        "timeout_ms": 300000,
                        "max_tokens": 8192,
                        "secret_ref": None,
                    }
                ]
            }
            (overrides_dir / "bifrost_overrides.yaml").write_text(
                yaml.dump(overrides, default_flow_style=False), encoding="utf-8"
            )

            doctor = _run_onex(["doctor"], home, cli)
            assert doctor.returncode == 0, (
                f"onex doctor exit {doctor.returncode}:\n{doctor.stdout}{doctor.stderr}"
            )
            assert "Error: " not in doctor.stdout
            assert "Error: " not in doctor.stderr
            assert "Traceback" not in doctor.stdout
            assert "Traceback" not in doctor.stderr

            health = _run_onex(["health"], home, cli)
            assert health.returncode == 0, (
                f"onex health exit {health.returncode}:\n{health.stdout}{health.stderr}"
            )
            assert "Error: " not in health.stdout
            assert "Error: " not in health.stderr
            assert "Traceback" not in health.stdout
            assert "Traceback" not in health.stderr
        finally:
            server.shutdown()
            server.server_close()

    def test_doctor_exit_nonzero_without_local_model(self, tmp_path: Path) -> None:
        """Positive control: no model configured means doctor reports UNHEALTHY."""
        cli = str(Path(sys.executable).parent / "onex")
        home = tmp_path / "home"
        home.mkdir()

        init_result = _run_onex(["local", "init"], home, cli)
        assert init_result.returncode == 0, (
            f"onex local init failed: {init_result.stdout}{init_result.stderr}"
        )

        doctor = _run_onex(["doctor"], home, cli)
        assert doctor.returncode == 1, (
            f"expected doctor exit 1 without a model, got {doctor.returncode}:\n"
            f"{doctor.stdout}{doctor.stderr}"
        )
        combined = doctor.stdout + doctor.stderr
        assert "local model" in combined.lower() or "local_model" in combined.lower(), (
            f"doctor exit 1 but output does not name the local-model check:\n{combined}"
        )
