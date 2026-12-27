# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Pure judgement of declared plugins by their own folder's content (OMN-20266)."""

from __future__ import annotations

from omnimarket.models.model_plugin_folder_judgement import (
    EnumPluginFolderFindingKind,
    ModelPluginFolderFinding,
    ModelPluginFolderJudgeRequest,
    ModelPluginFolderJudgeResult,
    ModelPluginFolderState,
)


class HandlerHostDriftPluginFolder:
    """Judge each declared plugin by its own folder, never by ancestry or version.

    Pure compute: the installed revision and the changed paths arrive in the
    request, so this handler performs no I/O of its own.
    """

    def handle(
        self, request: ModelPluginFolderJudgeRequest
    ) -> ModelPluginFolderJudgeResult:
        """Judge every declared plugin in request order, at most one finding each."""
        findings: list[ModelPluginFolderFinding] = []
        judged: list[str] = []
        skipped: list[str] = []
        for plugin in request.plugins:
            if plugin.has_integrity_script:
                skipped.append(plugin.name)
                continue
            judged.append(plugin.name)
            finding = self._judge(plugin, request.merged_tip)
            if finding is not None:
                findings.append(finding)
        return ModelPluginFolderJudgeResult(
            findings=tuple(findings),
            judged=tuple(judged),
            skipped=tuple(skipped),
        )

    @staticmethod
    def _judge(
        plugin: ModelPluginFolderState, merged_tip: str
    ) -> ModelPluginFolderFinding | None:
        """Return the single finding for one plugin, or None when it is not drift."""
        changed_paths: tuple[str, ...] = ()
        if plugin.installed_revision is None:
            if not plugin.required:
                return None
            kind = EnumPluginFolderFindingKind.PLUGIN_MISSING
            detail = f"{kind.value}: required plugin {plugin.name} is not installed"
        elif plugin.changed_paths is None:
            kind = EnumPluginFolderFindingKind.PLUGIN_UNREAD
            detail = (
                f"{kind.value}: difference for {plugin.name} between "
                f"{plugin.installed_revision[:12]} and {merged_tip[:12]} "
                f"under {plugin.plugin_folder} could not be read"
            )
        else:
            prefix = f"{plugin.plugin_folder}/"
            changed_paths = tuple(
                path
                for path in plugin.changed_paths
                if path == plugin.plugin_folder or path.startswith(prefix)
            )
            if not changed_paths:
                return None
            kind = EnumPluginFolderFindingKind.PLUGIN_BEHIND
            detail = (
                f"{kind.value}: {plugin.installed_revision[:12]}..{merged_tip[:12]} "
                f"differs in {len(changed_paths)} path(s) under {plugin.plugin_folder}"
            )
        return ModelPluginFolderFinding(
            name=plugin.name,
            kind=kind,
            changed_paths=changed_paths,
            detail=detail,
        )


__all__: list[str] = ["HandlerHostDriftPluginFolder"]
