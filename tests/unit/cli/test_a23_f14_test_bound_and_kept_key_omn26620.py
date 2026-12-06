# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23 fixer f14, items 1-2: the model test's bound, and a re-add
that fails leaves the key already saved exactly as it was.

Failure modes each test catches:

* T1 a cold model on the customer's own machine or LAN (a 27B model on llama.cpp)
  is cut off after the hosted bound of 60 s; or a hosted provider waits 300 s.
* T2 the "Waiting for <model> to answer (up to N s)..." line names a bound the
  test does not use.
* P1 a re-add of a provider whose key is already saved, refused by the provider
  or stopped part way (SIGTERM), removes or changes the saved key, its URL or its
  model list ("nothing is saved" means nothing NEW, A23).

The providers are fakes on 127.0.0.1; HOME is a temp folder.
"""

from __future__ import annotations

import select
import signal
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from omnimarket.cli.cli_secret import models_group
from omnimarket.handlers.routing.local_byok_route import local_url_backend_id
from omnimarket.nodes.node_model_setup_effect.handlers import (
    handler_model_setup as setup,
)
from tests.projection.test_omn20816_dashboard_model_keys import (  # noqa: F401
    _OAI_KEY,
    _OAI_MODEL,
    _backend,
    delegations,
)
from tests.unit.cli.test_a23_f10_models_add_customer_words_omn26620 import (
    KEY,
    MODEL,
    ONEX,
    _env,
    _Fake,
    _Handler,
)

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("provider", "url", "bound"),
    [
        ("local", None, 300),
        ("openai_compatible", "http://127.0.0.1:8080", 300),
        ("openai_compatible", "http://localhost:8080/v1", 300),
        ("openai_compatible", "http://gpu-box.lan:8080/v1", 300),
        ("openai_compatible", "http://[fd00::5]:11434", 300),
        ("openai_compatible", "http://169.254.1.5:11434", 300),
        ("openai_compatible", "https://api.together.example/v1", 60),
        ("openai", None, 60),
        ("openrouter", None, 60),
    ],
)
def test_t1_the_bound_is_five_minutes_only_for_a_near_server(
    provider: str, url: str | None, bound: int
) -> None:
    assert setup.model_test_bound(provider, url) == bound


def test_t1_the_pinned_run_uses_the_bound_of_its_backend(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[object] = []

    def run(*_args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        seen.append(kwargs.get("timeout"))
        return subprocess.CompletedProcess([], 0, "", "")

    monkeypatch.setattr(setup.subprocess, "run", run)
    setup.run_pinned_delegation(local_url_backend_id(1))
    setup.run_pinned_delegation(local_url_backend_id(2))
    setup.run_pinned_delegation(_backend("openai"))
    assert seen == [300, 300, 60]


def test_t2_a_hosted_add_says_sixty_seconds(delegations: Any) -> None:  # noqa: F811
    delegations.models[_backend("openai")] = _OAI_MODEL
    added = CliRunner().invoke(
        models_group, ["add", "openai", "--model", _OAI_MODEL], input=_OAI_KEY
    )
    assert added.exit_code == 0, added.output
    assert f"Waiting for {_OAI_MODEL} to answer (up to 60 s)..." in added.output


def _serve(mode: str) -> _Fake:
    import threading

    server = _Fake(("127.0.0.1", 0), _Handler)
    server.mode = mode
    server.release = threading.Event()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def _stop(server: _Fake) -> None:
    server.release.set()
    server.shutdown()
    server.server_close()


def _onex(
    home: Path, *args: str, key: str | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [ONEX, *args],
        input=(key + "\n") if key else None,
        capture_output=True,
        text=True,
        env=_env(home),
        cwd=home,
        timeout=170,
        check=False,
    )


def _add_args(port: int) -> list[str]:
    return [
        "models",
        "add",
        "openai_compatible",
        "--url",
        f"http://127.0.0.1:{port}",
        "--model",
        MODEL,
    ]


def _saved_row(home: Path) -> str:
    listed = _onex(home, "models", "list").stdout
    return next(
        row for row in listed.splitlines() if row.startswith("OpenAI-compatible")
    )


def _first_key_still_works(home: Path, good: _Fake, before: str) -> None:
    after = _saved_row(home)
    assert after == before, (before, after)
    assert "not set up" not in after, after
    tested = _onex(home, "models", "test", "openai_compatible")
    assert tested.returncode == 0, tested.stdout + tested.stderr


def test_t2_p1_a_refused_re_add_keeps_the_saved_key(tmp_path: Path) -> None:
    good, bad = _serve("ok"), _serve("401")
    try:
        first = _onex(tmp_path, *_add_args(good.server_port), key=KEY)
        said = first.stdout + first.stderr
        assert first.returncode == 0, said
        # T2: a loopback server is waited on for five minutes, and the line says so.
        assert f"Waiting for {MODEL} to answer (up to 300 s)..." in said, said
        before = _saved_row(tmp_path)
        again = _onex(tmp_path, *_add_args(bad.server_port), key="sk-test-edge-9999")
        assert again.returncode == 1, again.stdout + again.stderr
        _first_key_still_works(tmp_path, good, before)
    finally:
        _stop(good)
        _stop(bad)


def test_p1_a_re_add_stopped_part_way_keeps_the_saved_key(tmp_path: Path) -> None:
    good, slow = _serve("ok"), _serve("slow")
    try:
        first = _onex(tmp_path, *_add_args(good.server_port), key=KEY)
        assert first.returncode == 0, first.stdout + first.stderr
        before = _saved_row(tmp_path)
        proc = subprocess.Popen(
            [ONEX, *_add_args(slow.server_port)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            env=_env(tmp_path),
            cwd=tmp_path,
        )
        assert proc.stdin is not None
        assert proc.stdout is not None
        proc.stdin.write("sk-test-edge-9999\n")
        proc.stdin.close()
        seen = ""
        deadline = time.monotonic() + 90
        while "Waiting for" not in seen and time.monotonic() < deadline:
            ready, _, _ = select.select([proc.stdout], [], [], 1)
            if ready:
                line = proc.stdout.readline()
                if not line:
                    break
                seen += line
        assert "Waiting for" in seen, seen
        time.sleep(2)  # the test delegation is running now
        proc.send_signal(signal.SIGTERM)
        rest = proc.stdout.read()
        proc.wait(timeout=60)
        assert proc.returncode != 0, seen + rest
        _first_key_still_works(tmp_path, good, before)
    finally:
        _stop(good)
        _stop(slow)
