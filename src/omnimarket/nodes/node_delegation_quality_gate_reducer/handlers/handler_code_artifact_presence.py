# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Whether a code-generation answer contains an actual artifact."""

from __future__ import annotations

import ast
import re

from omnimarket.nodes.node_delegation_quality_gate_reducer.handlers.code_artifact_blocks import (
    _JSON_FENCE_LANG_TAGS,
    _PYTHON_FENCE_LANG_TAGS,
    _YAML_FENCE_LANG_TAGS,
    _block_is_code_artifact,
    _extract_fenced_code_blocks_with_lang,
    _is_json_edit_artifact,
    _is_search_replace_artifact,
    _python_tree_is_code_artifact,
    _strip_markdown_code_fence,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.handlers.prompt_artifact_language import (
    _PROMPT_PYTHON_RE,
    prompt_requested_artifact_language,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.models.model_code_artifact_presence import (
    ModelCodeArtifactPresence,
    ModelCodeArtifactPresenceRequest,
    ModelCodeLanguageEntry,
)

_SUPPORTED_FENCE_LANG_TAGS: frozenset[str] = (
    _PYTHON_FENCE_LANG_TAGS | _YAML_FENCE_LANG_TAGS | _JSON_FENCE_LANG_TAGS
)


def _declaration_rule(entry: ModelCodeLanguageEntry, body: str) -> bool:
    """Whether a body declares code in the entry's language."""

    def _replace(match: re.Match[str]) -> str:
        return " " if match.group(0).startswith("/") else '""'

    cleaned = re.sub(entry.text_and_comments, _replace, body)
    for opening, closing in (("{", "}"), ("(", ")"), ("[", "]")):
        if cleaned.count(opening) != cleaned.count(closing):
            return False
    # A run of blanks means what one blank means to every declaration, and the
    # patterns backtrack over long runs: one runaway answer would stall the gate.
    cleaned = re.sub(r"\n(?: ?\n)+", "\n", re.sub(r"[^\S\n]+", " ", cleaned))
    return any(
        re.search(declaration, cleaned, re.MULTILINE)
        for declaration in entry.declarations
    )


class HandlerCodeArtifactPresence:
    """Reads whether an answer contains a code artifact."""

    def handle(
        self, request: ModelCodeArtifactPresenceRequest
    ) -> ModelCodeArtifactPresence:
        content = request.content
        task_prompt = request.task_prompt
        stripped = content.strip()
        if not stripped:
            return ModelCodeArtifactPresence(presence="absent")
        if _is_json_edit_artifact(stripped) or _is_search_replace_artifact(stripped):
            return ModelCodeArtifactPresence(presence="present")
        tagged_blocks = _extract_fenced_code_blocks_with_lang(stripped)
        by_tag: dict[str, ModelCodeLanguageEntry] = {
            tag: entry for entry in request.languages.languages for tag in entry.tags
        }
        if any(language in by_tag for language, _ in tagged_blocks):
            return self._handle_table_blocks(tagged_blocks, task_prompt, by_tag)
        requested = prompt_requested_artifact_language(task_prompt)
        if tagged_blocks and any(
            _block_is_code_artifact(
                body,
                language=language or requested or "",
                task_prompt=task_prompt,
            )
            for language, body in tagged_blocks
        ):
            return ModelCodeArtifactPresence(presence="present")
        if requested is not None and not tagged_blocks:
            if _block_is_code_artifact(
                stripped, language=requested, task_prompt=task_prompt
            ):
                return ModelCodeArtifactPresence(presence="present")
            return ModelCodeArtifactPresence(presence="absent")
        try:
            tree = ast.parse(_strip_markdown_code_fence(content))
        except SyntaxError:
            return ModelCodeArtifactPresence(presence="absent")
        if _python_tree_is_code_artifact(tree, task_prompt=task_prompt):
            return ModelCodeArtifactPresence(presence="present")
        return ModelCodeArtifactPresence(presence="absent")

    @staticmethod
    def _handle_table_blocks(
        tagged_blocks: list[tuple[str, str]],
        task_prompt: str | None,
        by_tag: dict[str, ModelCodeLanguageEntry],
    ) -> ModelCodeArtifactPresence:
        """Evaluate only parsed-language and table-tagged blocks."""
        prompt_allows_table = (
            not (task_prompt and _PROMPT_PYTHON_RE.search(task_prompt))
            and prompt_requested_artifact_language(task_prompt) is None
        )
        for language, body in tagged_blocks:
            if not language:
                continue
            if language in by_tag:
                entry = by_tag[language]
                if prompt_allows_table and _declaration_rule(entry, body):
                    return ModelCodeArtifactPresence(
                        presence="present", language=entry.name
                    )
                continue
            if language in _SUPPORTED_FENCE_LANG_TAGS and _block_is_code_artifact(
                body, language=language, task_prompt=task_prompt
            ):
                return ModelCodeArtifactPresence(presence="present")
        return ModelCodeArtifactPresence(presence="absent")
