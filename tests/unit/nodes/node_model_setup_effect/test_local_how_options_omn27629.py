"""OMN-27629: the sentence that tells a person how to add a Local Provider names
only options ``onex models add`` really has.

Failure it catches: the sentence said "add --key when the server needs one", but
``onex models add`` has no ``--key`` option (a Local Provider takes no key under
the ten-provider ruling), so a person who followed it got "No such option".
"""

from __future__ import annotations

import re

import click


def _add_command_options() -> set[str]:
    from omnimarket.cli.cli_secret import models_group

    add = models_group.commands["add"]
    return {
        opt
        for param in add.params
        if isinstance(param, click.Option)
        for opt in (*param.opts, *param.secondary_opts)
    }


def test_every_option_the_local_provider_sentence_names_exists() -> None:
    from omnimarket.handlers.handler_model_keys import LOCAL_HOW

    named = set(re.findall(r"(?<![\w-])--[a-z][a-z-]*", LOCAL_HOW))
    assert named, "the sentence names no option, so this test checks nothing"
    missing = named - _add_command_options()
    assert not missing, (
        f"LOCAL_HOW names options onex models add lacks: {sorted(missing)}"
    )


def test_the_local_provider_sentence_says_it_takes_no_key() -> None:
    from omnimarket.handlers.handler_model_keys import LOCAL_HOW

    assert "openai_compatible" in LOCAL_HOW


def test_a_local_server_that_refuses_access_is_not_told_to_use_a_missing_option() -> (
    None
):
    """A local server answering 401 used to be told "add it with --key", an option
    ``onex models add`` does not have."""
    from omnimarket.handlers.model_failure_words import plain_failure

    said = plain_failure(
        "provider_auth_failed: the provider refused the key",
        label="Local Provider",
        local=True,
        endpoint="http://127.0.0.1:8000/v1/chat/completions",
    )
    named = set(re.findall(r"(?<![\w-])--[a-z][a-z-]*", said))
    missing = named - _add_command_options()
    assert not missing, (
        f"{said!r} names options onex models add lacks: {sorted(missing)}"
    )
    assert "openai_compatible" in said, said


def test_the_app_words_for_a_refusing_local_server_name_no_option() -> None:
    from omnimarket.handlers.model_failure_words import plain_failure

    said = plain_failure(
        "provider_auth_failed: the provider refused the key",
        label="Local Provider",
        local=True,
        app=True,
    )
    assert "--" not in said, said
    assert "OpenAI-compatible" in said, said
