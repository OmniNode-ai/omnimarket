# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Retained behavior checks required before retiring the port inventory."""

import errno
from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from omnimarket.models.agent_performance_review.model_agent_performance_review_requests import (
    ModelAgentPerformanceReviewFinishRequest,
)

from .test_orchestrator_handlers import (
    build_finish,
    build_start,
    handler,
    start_request,
)
from .test_orchestrator_handlers import context as context


def test_start_finish_return_identity_and_await_human_review(context):
    started = handler(build_start, context).handle(start_request())
    assert started.task_id
    finished = handler(build_finish, context).handle(
        ModelAgentPerformanceReviewFinishRequest(
            task_id=started.task_id, event_id="finish", result="Done"
        )
    )
    assert finished.task_id == started.task_id
    assert finished.status == "awaiting_review"


def test_both_skills_offer_rating_link_without_expiry_claim():
    root = Path(__file__).resolve().parents[2] / "src/omnimarket/adapters"
    paths = (
        root / "codex/skills/agent-performance-review/SKILL.md",
        root / "claude_code/agent-performance-review_SKILL.md",
    )
    for path in paths:
        content = path.read_text(encoding="utf-8").lower()
        assert "rate this task" in content
        assert "24-hour" not in content
        assert "24 hours" not in content
        assert "24h" not in content


def test_missing_and_malformed_settings_fail_without_writes(tmp_path):
    from omnimarket.models.agent_performance_review.model_agent_performance_review_error import (
        AgentPerformanceReviewError,
    )
    from omnimarket.nodes.node_agent_performance_review_form_effect.runtime_agent_performance_review_local import (
        load_settings,
        load_settings_if_present,
    )

    missing = tmp_path / "missing.json"
    assert load_settings_if_present(missing) is None
    with pytest.raises(AgentPerformanceReviewError):
        load_settings(missing)
    assert not missing.exists()
    broken = tmp_path / "broken.json"
    broken.write_text("{broken", encoding="utf-8")
    broken.chmod(0o600)
    with pytest.raises(AgentPerformanceReviewError):
        load_settings(broken)
    assert broken.read_text(encoding="utf-8") == "{broken"


def test_serve_child_without_settings_refuses_without_creating_files(tmp_path):
    import subprocess
    import sys

    path = tmp_path / "missing" / "apr.json"
    child = subprocess.run(
        [
            sys.executable,
            "-m",
            "omnimarket.nodes.node_agent_performance_review_form_effect.cli",
            "--settings",
            str(path),
            "serve-guarded",
        ],
        capture_output=True,
        timeout=10,
        check=False,
    )
    assert child.returncode != 0
    assert not path.parent.exists()


def test_symlinked_settings_and_identity_key_are_refused(tmp_path):
    from omnimarket.models.agent_performance_review.model_agent_performance_review_error import (
        AgentPerformanceReviewError,
    )
    from omnimarket.nodes.node_agent_performance_review_form_effect.runtime_agent_performance_review_local import (
        identity_key,
        load_settings,
    )

    target = tmp_path / "target"
    target.write_bytes(b"a" * 32)
    target.chmod(0o600)
    link = tmp_path / "link"
    link.symlink_to(target)
    with pytest.raises(AgentPerformanceReviewError):
        load_settings(link)
    (tmp_path / "form-identity.key").symlink_to(target)
    with pytest.raises(OSError, match=r".") as refused_key:
        identity_key(SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path)))
    assert refused_key.value.errno == errno.ELOOP
    assert target.read_bytes() == b"a" * 32


def test_lifecycle_lock_hardens_mode_and_refuses_symlink(tmp_path):
    from omnimarket.nodes.node_agent_performance_review_form_effect.runtime_agent_performance_review_local import (
        _lock,
    )

    settings = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    lock = tmp_path / "form.lock"
    lock.touch(mode=0o644)
    lock.chmod(0o644)
    with _lock(settings, None):
        assert lock.stat().st_mode & 0o777 == 0o600
    lock.unlink()
    target = tmp_path / "target"
    target.write_text("safe", encoding="utf-8")
    lock.symlink_to(target)
    with pytest.raises(OSError, match=r".") as refused_lock, _lock(settings, None):
        pass
    assert refused_lock.value.errno == errno.ELOOP
    assert target.read_text(encoding="utf-8") == "safe"


@pytest.mark.parametrize("command", ["status", "stop"])
def test_uninitialized_status_and_stop_are_read_only(tmp_path, command):
    from omnimarket.nodes.node_agent_performance_review_form_effect.cli import (
        performance_review_group,
    )

    path = tmp_path / "missing" / "apr.json"
    result = CliRunner().invoke(
        performance_review_group, ["--settings", str(path), command]
    )
    assert result.exit_code == 0, result.output
    assert result.output.strip() == "not running"
    assert not path.parent.exists()


def test_concurrent_first_initialization_converges(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    from omnimarket.nodes.node_agent_performance_review_form_effect import (
        runtime_agent_performance_review_local as runtime,
    )

    ports_allocated = []

    class FakeSocket:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def bind(self, _address):
            pass

        def getsockname(self):
            ports_allocated.append(20001 + len(ports_allocated))
            return ("127.0.0.1", ports_allocated[-1])

    settings = tmp_path / "settings" / "apr.json"
    monkeypatch.setattr(runtime.socket, "socket", lambda *_args: FakeSocket())

    def initialize():
        return runtime.initialize(settings, data_dir=tmp_path / "data")

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: initialize(), range(2)))
    assert results == [settings, settings]
    assert ports_allocated == [20001]
    assert runtime.load_settings(settings).form.port == 20001
    assert (tmp_path / "data" / "form-identity.key").stat().st_mode & 0o777 == 0o600


def test_unix_identity_rejects_invalid_proofs_and_rechecks_fresh_nonce(monkeypatch):
    import io
    import json
    import os
    import stat

    from omnimarket.nodes.node_agent_performance_review_form_effect.form_host import (
        control,
    )

    class SocketPath:
        parent = SimpleNamespace(
            lstat=lambda: SimpleNamespace(
                st_mode=stat.S_IFDIR | 0o700, st_uid=os.geteuid()
            )
        )

        def lstat(self):
            return SimpleNamespace(st_mode=stat.S_IFSOCK | 0o600, st_uid=os.geteuid())

        def __str__(self):
            return "/tmp/test.sock"

    key = b"k" * 32
    settings = SimpleNamespace(form=SimpleNamespace(port=30001))
    sent = []
    replies = ["missing", "forged", "nonascii", "oversized", "valid", "valid"]

    class FakeSocket:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def settimeout(self, _timeout):
            pass

        def connect(self, _path):
            pass

        def sendall(self, data):
            sent.append(json.loads(data))

        def makefile(self, _mode):
            kind = replies.pop(0)
            nonce = sent[-1]["nonce"]
            startup = "a" * 48
            proof = control._proof(key, nonce, 123, 30001, startup)
            data = {
                "pid": 123,
                "startup_nonce": startup,
                "version": 2,
                "guard": "denied",
                "proof": proof,
            }
            if kind == "missing":
                data.pop("proof")
            if kind == "forged":
                data["proof"] = "0" * 64
            if kind == "nonascii":
                data["proof"] = "é"
            if kind == "oversized":
                return io.BytesIO(b"{" + b"x" * 5000)
            return io.BytesIO(json.dumps(data).encode())

    monkeypatch.setattr(control, "control_socket_path", lambda _settings: SocketPath())
    monkeypatch.setattr(control.socket, "socket", lambda *_args: FakeSocket())
    for _ in range(4):
        assert control.identify(settings, key, 1.0) is None
    assert control.identify(settings, key, 1.0) == 123
    assert control.identify(settings, key, 1.0) == 123
    assert len({request["nonce"] for request in sent}) == 6
    assert all(key.hex() not in json.dumps(request) for request in sent)
