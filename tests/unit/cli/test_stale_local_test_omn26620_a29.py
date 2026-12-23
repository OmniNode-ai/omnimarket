# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 29, AC182, AC183 and AC185: ``onex models list`` shows a
Local Provider's last test only for a model it still has.

Seen 2026-12-22: the list showed a failed test of a model that had been replaced,
under the same backend id, by one nobody had tested.

Failure modes:
  S1  the old model's failure is shown against the model that replaced it.
  S2  the old model's pass is, so a model nobody tested reads as working.
  S3  a real failure of a model still set up is hidden.
  S4  another model's own test is hidden with the stale one.
  S5  a removed server's test is shown for the same model on another server.
  S6  with the first model replaced, one model's pass hides another's failure.
  S7  a replaced model's pass counts as a model tasks can use, so the last key that
      works can be removed.
  S8  setup asks about one model on one server and is told of the test of the model
      it replaced, because that one is set up there again under another id.
  S9  with the first model replaced, one model's failure hides that another works,
      so the last key cannot be removed.
  S10 a failed task is recorded for a server whose address only starts the same,
      or for none when the settings file writes the address with one slash more.
  S11 after a reorder, an older pass hides that every local model fails now, so
      the list says it works and the last key can be removed.
  S12 a block copied by hand in the settings file keeps the first one's id, and the
      list stops with an error, or shows one model's test as the other's.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest
import yaml

from omnimarket.handlers.setup_model_connections import provider_status
from omnimarket.nodes.node_model_setup_effect.handlers.handler_model_setup import (
    HandlerModelSetup,
)
from tests.unit.cli.test_local_failed_skip_omn26620 import (
    _A,
    _B,
    _HANDLER,
    _backends,
    _key,
    _local_row,
    _models,
    _Pinned,
    _test_local,
    _two_models,
    state,
)
from tests.unit.cli.test_model_setup_local_url_omn21162 import (
    _OpenAICompatible,
    _serve,
    server,
)

pytestmark = pytest.mark.unit

__all__ = ["pytestmark", "server", "state"]

_NEW = "replacement-model-30b"
_THIRD = "third-model-8b"


class _PinnedOnItsServer(_Pinned):
    """Its receipt names the server that answered, as a real run's does."""

    throttled: frozenset[str] | set[str] = frozenset()

    def __call__(self, backend_id: str) -> tuple[int, str, str]:
        if backend_id in self.throttled:
            attempt = {"backend_id": backend_id, "failure_class": "rate_limited"}
            said = json.dumps({"result": {"attempts": [attempt]}})
            return 1, f"{said}\n", "onex delegate failed: 429\n"
        code, out, err = super().__call__(backend_id)
        if code == 0:
            path = Path(err.split()[-1])
            receipt = json.loads(path.read_text("utf-8"))
            for backend in _backends(self.state):
                if backend["backend_id"] == backend_id:
                    receipt["endpoint"] = backend["endpoint_url"]
            path.write_text(json.dumps(receipt), encoding="utf-8")
        return code, out, err


@pytest.fixture
def pinned(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, state: Path) -> _Pinned:
    fake = _PinnedOnItsServer(tmp_path, state)
    monkeypatch.setattr(f"{_HANDLER}.run_pinned_delegation", fake)
    return fake


@pytest.fixture
def other_server() -> Iterator[str]:
    yield from _serve(_OpenAICompatible)


def _replace(state: Path, old: str, new: str) -> None:
    """Another model under the same backend id, as an edited settings file has it."""
    path = state / "bifrost_overrides.yaml"
    data = yaml.safe_load(path.read_text("utf-8"))
    for backend in data["backends"]:
        if backend["model_name"] == old:
            backend["model_name"] = new
    path.write_text(yaml.safe_dump(data), encoding="utf-8")


def _listed() -> str:
    """The Local Provider's lines of ``onex models list``."""
    shown = _models("list")
    assert shown.exit_code == 0, shown.output
    lines = shown.output.splitlines()
    first = next(i for i, line in enumerate(lines) if line.startswith("Local"))
    more = []
    for line in lines[first + 1 :]:
        if not line.startswith("  "):
            break
        more.append(line)
    return "\n".join([lines[first], *more])


@pytest.mark.parametrize("failing", [("local-url",), ()], ids=["failed", "passed"])
def test_ac182_a_test_of_a_replaced_model_is_not_shown(
    server: str, pinned: _Pinned, state: Path, failing: tuple[str, ...]
) -> None:
    """S1, S2."""
    added = _models("add", "local", "--url", server, "--model", _A)
    assert added.exit_code == 0, added.output
    _test_local(pinned, *failing)
    assert ("FAILED" if failing else "last test passed") in _listed()
    _replace(state, _A, _NEW)
    shown = _listed()
    assert _A not in shown, shown
    assert "FAILED" not in shown, shown
    assert "passed" not in shown, shown
    assert "set up, not tested yet" in shown, shown
    assert _NEW in shown, shown
    assert "onex models test local" in shown, shown


def test_ac183_a_failed_test_of_a_model_still_set_up_is_shown(
    server: str, pinned: _Pinned, state: Path
) -> None:
    """S3."""
    added = _models("add", "local", "--url", server, "--model", _A)
    assert added.exit_code == 0, added.output
    _test_local(pinned, "local-url")
    shown = _listed()
    assert "last test FAILED" in shown, shown
    assert f"on {_A}" in shown, shown
    assert "onex models test local" in shown, shown


def test_ac182_the_other_models_own_test_still_shows(
    server: str, pinned: _Pinned, state: Path
) -> None:
    """S4."""
    _two_models(server)
    _test_local(pinned, "local-url")
    _replace(state, _A, _NEW)
    shown = _listed()
    assert _A not in shown, shown
    assert "last test passed" in shown, shown
    assert f"({_B})" in shown, shown


def test_ac182_a_removed_servers_test_is_not_shown_for_another_server(
    server: str, other_server: str, pinned: _Pinned, state: Path
) -> None:
    """S5."""
    for url in (server, other_server):
        added = _models("add", "local", "--url", url, "--model", _A)
        assert added.exit_code == 0, added.output
    _test_local(pinned, "local-url")
    assert "last test FAILED" in _listed()
    removed = _models("remove", "local", "--model", _A, "--url", server)
    assert removed.exit_code == 0, removed.output
    shown = _listed()
    assert "FAILED" not in shown, shown
    assert "last test passed" in shown, shown  # the other server's own test


def test_ac182_a_failure_is_shown_before_another_models_pass(
    server: str, pinned: _Pinned, state: Path
) -> None:
    """S6."""
    _two_models(server)
    added = _models("add", "local", "--url", server, "--model", _THIRD)
    assert added.exit_code == 0, added.output
    rows = yaml.safe_load((state / "bifrost_overrides.yaml").read_text("utf-8"))
    ids = {b["model_name"]: b["backend_id"] for b in rows["backends"]}
    _test_local(pinned, ids[_THIRD])
    _replace(state, _A, _NEW)
    shown = _listed()
    assert "last test FAILED" in shown, shown
    assert f"on {_THIRD}" in shown, shown


def test_ac185_a_replaced_models_pass_does_not_free_the_last_key(
    server: str, pinned: _Pinned, state: Path
) -> None:
    """S7."""
    added = _models("add", "local", "--url", server, "--model", _A)
    assert added.exit_code == 0, added.output
    _key()
    tested = _models("test", "openrouter")
    assert tested.exit_code == 0, tested.output
    _replace(state, _A, _NEW)
    removed = _models("remove", "openrouter")
    assert removed.exit_code != 0, removed.output
    assert "last model delegation can use" in removed.output, removed.output
    _test_local(pinned)
    removed = _models("remove", "openrouter")
    assert removed.exit_code == 0, removed.output


def test_ac185_setup_is_told_only_of_the_model_it_asks_about(
    server: str, pinned: _Pinned, state: Path
) -> None:
    """S8."""
    added = _models("add", "local", "--url", server, "--model", _A)
    assert added.exit_code == 0, added.output
    _test_local(pinned)
    _replace(state, _A, _NEW)
    path = state / "bifrost_overrides.yaml"
    data = yaml.safe_load(path.read_text("utf-8"))
    again = {**data["backends"][0], "backend_id": "local-url-2", "model_name": _A}
    data["backends"].append(again)
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    (asked,) = provider_status("local", server, (_NEW,))
    assert asked.set_up
    assert asked.last_test is None, asked.last_test
    _test_local(pinned)
    for model in (_NEW, _A):
        (asked,) = provider_status("local", server, (model,))
        assert asked.last_test is not None
        assert asked.last_test.model == model


def test_ac185_one_working_model_frees_the_last_key(
    server: str, pinned: _Pinned, state: Path
) -> None:
    """S9."""
    _two_models(server)
    added = _models("add", "local", "--url", server, "--model", _THIRD)
    assert added.exit_code == 0, added.output
    _key()
    tested = _models("test", "openrouter")
    assert tested.exit_code == 0, tested.output
    ids = {b["model_name"]: b["backend_id"] for b in _backends(state)}
    _test_local(pinned, ids[_THIRD])
    _replace(state, _A, _NEW)
    assert "last test FAILED" in _listed()
    removed = _models("remove", "openrouter")
    assert removed.exit_code == 0, removed.output


@pytest.mark.parametrize("slash", ["", "/"], ids=["plain", "slash"])
def test_ac185_a_failed_task_is_recorded_on_its_own_server(
    server: str, pinned: _Pinned, state: Path, slash: str
) -> None:
    """S10."""
    added = _models("add", "local", "--url", server, "--model", _A)
    assert added.exit_code == 0, added.output
    path = state / "bifrost_overrides.yaml"
    data = yaml.safe_load(path.read_text("utf-8"))
    (row,) = data["backends"]
    own = f"{server}{slash}/v1/chat/completions"
    longer = f"{server}1/v1/chat/completions"  # port 80 and port 801
    data["backends"] = [
        {**row, "endpoint_url": longer},
        {**row, "backend_id": "local-url-2", "endpoint_url": own},
    ]
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    kept = HandlerModelSetup().record_task_failure(
        "local",
        _A,
        "onex could not connect to the server.",
        server_url=f"{server}{slash}",
    )
    assert kept is not None
    assert (kept.backend_id, kept.endpoint) == ("local-url-2", own)


def test_ac185_two_blocks_with_one_id_keep_their_own_tests(
    server: str, pinned: _Pinned, state: Path
) -> None:
    """S12."""
    _two_models(server)
    _test_local(pinned)
    path = state / "bifrost_overrides.yaml"
    data = yaml.safe_load(path.read_text("utf-8"))
    data["backends"] = [{**b, "backend_id": "local-url"} for b in data["backends"]]
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    assert f"({_A})" in _listed()
    tests = {m["model"]: m["last_test"] for m in _local_row()["local_models"]}
    assert set(tests) == {_A, _B}
    assert tests[_A] is not None
    assert tests[_A]["model"] == _A
    assert tests[_B] is None  # the one stored test under that id is the other's


def test_ac185_an_older_pass_does_not_hide_that_every_model_fails_now(
    server: str, pinned: _Pinned, state: Path
) -> None:
    """S11."""
    _two_models(server)
    _key()
    tested = _models("test", "openrouter")
    assert tested.exit_code == 0, tested.output
    _test_local(pinned)
    handler = HandlerModelSetup()
    said = "onex could not connect to the server."
    assert handler.record_task_failure("local", _B, said, server_url=server)
    moved = _models("reorder", "local", _B, _A)
    assert moved.exit_code == 0, moved.output
    assert handler.record_task_failure("local", _A, said, server_url=server)
    assert "last test FAILED" in _listed(), _listed()
    removed = _models("remove", "openrouter")
    assert removed.exit_code != 0, removed.output
