"""The stand-in records every read of the environment, whatever the name (OMN-26906, AC4)."""

from __future__ import annotations

import os
from os import environ as bound_before
from os import getenv

import pytest

from tests.nodes.node_sprint_closer_effect.env_reads import EnvReads

pytestmark = pytest.mark.unit

FORMS = {
    "index": lambda name: os.environ[name],
    "get": lambda name: os.environ.get(name),
    "contains": lambda name: name in os.environ,
    "getenv": lambda name: os.getenv(name),
    "imported_getenv": lambda name: getenv(name),
    "imported_environ": lambda name: bound_before.get(name),
    "expandvars": lambda name: os.path.expandvars(f"${name}"),
}


@pytest.mark.parametrize("form", sorted(FORMS))
def test_running_image_settings_from_store_env_recorder_sees_each_form(
    monkeypatch: pytest.MonkeyPatch, form: str
) -> None:
    monkeypatch.setenv("INVENTED_NAME_ONE", "x")
    reads = EnvReads(monkeypatch)
    FORMS[form]("INVENTED_NAME_ONE")
    assert [r.name for r in reads.seen] == ["INVENTED_NAME_ONE"]
    assert reads.seen[0].path.endswith(
        "test_running_image_settings_from_store_env_recorder.py"
    )
    assert "FORMS" not in reads.seen[0].line


def test_running_image_settings_from_store_env_recorder_sees_a_whole_copy_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reads = EnvReads(monkeypatch)
    copied = dict(os.environ)
    assert copied
    assert [(r.name, r.line) for r in reads.seen] == [
        ("*", "copied = dict(os.environ)")
    ]
