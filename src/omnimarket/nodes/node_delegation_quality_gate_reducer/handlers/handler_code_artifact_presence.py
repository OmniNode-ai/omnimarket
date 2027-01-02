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

#: A prompt that asks for Python also by a signature, a stub file or a version. Only the table of languages
#: without a parser reads this; what language an untagged answer has is still asked of the prompt as before.
_ASKS_FOR_PYTHON_RE = re.compile(
    r"\bpython[\d.]*\b|\bpytest\b|\.pyi?\b|\bdef\s+[A-Za-z_]\w*\s*\(", re.IGNORECASE
)

#: What a prompt calls the thing it asks for. A language is asked for as "in Go" or as "a small Go function";
#: the same letters elsewhere ("go on", "a swift reply") are an ordinary word.
_ASKED_THING = (
    r"(?:function|method|class|struct|module|program|script|snippet|code|type|interface|"
    r"protocol|implementation|helper|package|file)s?"
)

_CLOSED_BY: dict[str, str] = {"{": "}", "(": ")", "[": "]"}


def _without_text_and_comments(entry: ModelCodeLanguageEntry, body: str) -> str:
    """The body with every string as an empty one and every comment as a space."""
    kept: list[str] = []
    position = 0
    while (
        match := re.compile(entry.text_and_comments).search(body, position)
    ) is not None:
        kept.append(body[position : match.start()])
        kept.append(" " if match.group(0).startswith(("//", "/*")) else '""')
        position = match.end()
        if entry.nested_comments and match.group(0).startswith("/*"):
            position = _end_of_nested_comment(body, match.start())
    return "".join([*kept, body[position:]])


def _end_of_nested_comment(body: str, start: int) -> int:
    """Where a block comment ends when every comment inside it has ended too."""
    depth = 0
    for mark in re.compile(r"/\*|\*/").finditer(body, start):
        depth += 1 if mark.group(0) == "/*" else -1
        if depth == 0:
            return mark.end()
    return len(body)


def _brackets_close_in_order(text: str) -> bool:
    """Whether every bracket is closed by its own kind, innermost first."""
    waiting: list[str] = []
    for mark in text:
        if mark in _CLOSED_BY:
            waiting.append(_CLOSED_BY[mark])
        elif mark in _CLOSED_BY.values() and (not waiting or waiting.pop() != mark):
            return False
    return not waiting


def _declaration_rule(entry: ModelCodeLanguageEntry, body: str) -> bool:
    """Whether a body declares code in the entry's language."""
    cleaned = _without_text_and_comments(entry, body)
    # The patterns backtrack over long runs of blanks: one runaway answer would
    # stall the gate. An empty line stays one, because it ends a declaration.
    cleaned = re.sub(r"\n(?: ?\n)+", "\n\n", re.sub(r"[^\S\n]+", " ", cleaned))
    return _brackets_close_in_order(cleaned) and any(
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
        """Evaluate the blocks of an answer that has a table-tagged one.

        A block of no table language is read as it is without the table. One that names no
        language with a parser counts for nothing when the prompt asks for the language of a
        table block beside it.
        """
        requested = prompt_requested_artifact_language(task_prompt)
        prompt_allows_table = requested is None and not (
            task_prompt and _ASKS_FOR_PYTHON_RE.search(task_prompt)
        )
        names = {
            name
            for language, _ in tagged_blocks
            if language in by_tag
            for name in (by_tag[language].name, *by_tag[language].tags)
        }
        asks_for_table_language = prompt_allows_table and any(
            re.search(
                rf"\bin\s+{re.escape(name)}(?!\w)|\b(?:an?|the|some)\s+(?:[\w-]+\s+){{0,2}}"
                rf"{re.escape(name)}\s+{_ASKED_THING}\b",
                task_prompt or "",
                re.IGNORECASE,
            )
            for name in names
        )
        for language, body in tagged_blocks:
            if language in by_tag:
                entry = by_tag[language]
                if prompt_allows_table and _declaration_rule(entry, body):
                    return ModelCodeArtifactPresence(
                        presence="present", language=entry.name
                    )
            elif (
                language in _SUPPORTED_FENCE_LANG_TAGS - {""}
                or not asks_for_table_language
            ) and _block_is_code_artifact(
                body, language=language or requested or "", task_prompt=task_prompt
            ):
                return ModelCodeArtifactPresence(presence="present")
        return ModelCodeArtifactPresence(presence="absent")
