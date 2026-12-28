# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Split declared lab apply words into wrapper, passed, and refused."""

from __future__ import annotations

import shlex
from functools import lru_cache
from importlib import resources
from typing import NamedTuple

import yaml
from pydantic import BaseModel, ConfigDict, Field

from omnimarket.nodes.node_lab_rollout_scheduled_effect.models.model_apply_words import (
    ModelApplyWords,
    ModelApplyWordsResult,
)


class _ApplyConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    module: str = Field(min_length=1)
    dry_run_word: str = Field(min_length=1)
    default_tier: str = Field(min_length=1)
    required_flags: tuple[str, ...]
    value_flags: tuple[str, ...]
    passed_value_flags: tuple[str, ...]
    passed_switch_flags: tuple[str, ...]
    image_flags: tuple[str, ...]


@lru_cache(maxsize=1)
def _load_config() -> _ApplyConfig:
    loaded = yaml.safe_load(
        resources.files("omnimarket.nodes.node_lab_rollout_scheduled_effect")
        .joinpath("contract.yaml")
        .read_text()
    )
    return _ApplyConfig(**loaded["config"]["lab_rollout_apply"])


class _Split(NamedTuple):
    dry_run: bool
    wrapper: tuple[str, ...]
    passed: tuple[str, ...]
    refused: tuple[str, ...]


class HandlerApplyWords:
    """Refuse unknown words before the apply script is handed anything."""

    def handle(self, request: ModelApplyWords) -> ModelApplyWordsResult:
        config = _load_config()
        if request.command is not None:
            return self._handle_applier(request.command, request, config)
        return self._handle_cli(request, config)

    def _handle_applier(
        self, command: str, request: ModelApplyWords, config: _ApplyConfig
    ) -> ModelApplyWordsResult:
        argv = shlex.split(command)
        for flag, reference in request.images:
            argv.extend((flag, reference))
        if request.factory_image is not None:
            argv.extend(("--factory-image", request.factory_image))
        for index, word in enumerate(argv):
            if word == config.module or word.endswith("/runtime_lab_rollout_apply.py"):
                split = self._split_words(argv[index + 1 :], config)
                if split.refused:
                    raise ValueError(
                        f"refused or missing word(s): {', '.join(split.refused)}; nothing was run"
                    )
                if split.dry_run:
                    raise ValueError(
                        "the stored apply command is a dry run; nothing was run"
                    )
                break
        return ModelApplyWordsResult(argv=tuple(argv))

    def _handle_cli(
        self, request: ModelApplyWords, config: _ApplyConfig
    ) -> ModelApplyWordsResult:
        if "-h" in request.words or "--help" in request.words:
            return ModelApplyWordsResult(exit_code=0, output=self._usage(config))
        split = self._split_words(request.words, config)
        if split.refused:
            return ModelApplyWordsResult(
                exit_code=2,
                error=(
                    f"refused or missing word(s): {', '.join(split.refused)}; "
                    "nothing was run\n"
                ),
            )
        values = self._wrapper_values(split.wrapper)
        overlay_clone = values.get("--overlay-clone", "")
        ref = values.get("--ref", "")
        script = values.get("--script", "")
        namespace = values.get("--namespace", "")
        tier = values.get("--tier", config.default_tier)
        scratch_root = values.get("--scratch-root")
        if split.dry_run:
            lines = [
                f"tree: {overlay_clone} at {ref}, script {script}",
                f"namespace: {namespace} (tier {tier})",
            ]
            lines.extend(
                f"image: {flag}={value}"
                for flag, value in self._image_pairs(split.passed, config)
            )
            return ModelApplyWordsResult(
                exit_code=0,
                output="\n".join(lines) + "\n",
                overlay_clone=overlay_clone,
                ref=ref,
                script=script,
                namespace=namespace,
                tier=tier,
                scratch_root=scratch_root,
                passed=split.passed,
            )
        return ModelApplyWordsResult(
            overlay_clone=overlay_clone,
            ref=ref,
            script=script,
            namespace=namespace,
            tier=tier,
            scratch_root=scratch_root,
            passed=split.passed,
        )

    @staticmethod
    def _usage(config: _ApplyConfig) -> str:
        flags = (
            *config.value_flags,
            *config.passed_value_flags,
            *config.passed_switch_flags,
        )
        lines = ["Usage: apply [options]", "", "Options:"]
        lines.extend(f"  {flag}" for flag in flags)
        lines.append(f"  {config.dry_run_word}")
        return "\n".join(lines) + "\n"

    @staticmethod
    def _wrapper_values(wrapper: tuple[str, ...]) -> dict[str, str]:
        values: dict[str, str] = {}
        index = 0
        while index < len(wrapper):
            word = wrapper[index]
            if "=" in word:
                name, _, value = word.partition("=")
                values[name] = value
                index += 1
            elif index + 1 < len(wrapper):
                values[word] = wrapper[index + 1]
                index += 2
            else:
                index += 1
        return values

    @staticmethod
    def _image_pairs(
        passed: tuple[str, ...], config: _ApplyConfig
    ) -> list[tuple[str, str]]:
        pairs: list[tuple[str, str]] = []
        for index, word in enumerate(passed[:-1]):
            if word in config.image_flags:
                pairs.append((word, passed[index + 1]))
        return pairs

    @staticmethod
    def _split_words(
        words: tuple[str, ...] | list[str], config: _ApplyConfig
    ) -> _Split:
        dry_run = config.dry_run_word in words
        remaining = [word for word in words if word != config.dry_run_word]
        wrapper: list[str] = []
        passed: list[str] = []
        refused: list[str] = []
        seen: set[str] = set()
        index = 0
        while index < len(remaining):
            word = remaining[index]
            if "=" in word and word.startswith("--"):
                name, _, value = word.partition("=")
                if name in config.value_flags and value and not value.startswith("--"):
                    wrapper.append(word)
                    seen.add(name)
                else:
                    refused.append(name)
                index += 1
                continue
            if word in config.value_flags:
                seen.add(word)
                if index + 1 >= len(remaining) or remaining[index + 1].startswith("--"):
                    refused.append(word)
                    index += 1
                else:
                    wrapper.extend((word, remaining[index + 1]))
                    index += 2
                continue
            if word in config.passed_value_flags:
                if index + 1 >= len(remaining) or remaining[index + 1].startswith("--"):
                    refused.append(word)
                    index += 1
                else:
                    passed.extend((word, remaining[index + 1]))
                    index += 2
                continue
            if word in config.passed_switch_flags:
                passed.append(word)
                index += 1
                continue
            refused.append(word)
            index += 1
        for flag in config.required_flags:
            if flag not in seen:
                refused.append(flag)
        return _Split(
            dry_run=dry_run,
            wrapper=tuple(wrapper),
            passed=tuple(passed),
            refused=tuple(refused),
        )
