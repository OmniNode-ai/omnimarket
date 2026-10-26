# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Synthetic host rows and deployment overlays for placement replays."""

import json
from pathlib import Path

import yaml

from omnimarket.nodes.node_landing_placement_effect.handlers import (
    handler_landing_placement as lp,
)

ROWS = [
    {"name": "mac", "local": True, "engines": list(lp.CLAUDE_ENGINES), "gh": True},
    {
        "name": "n14",
        "target": "192.0.2.14",
        "engines": list(lp.CLAUDE_ENGINES),
        "gh": True,
        "reserve": 0,
    },
    {"name": "n11", "target": "192.0.2.11", "engines": [], "cap": 2, "reserve": 0},
    {"name": "n12", "target": "192.0.2.12", "engines": [], "cap": 2, "reserve": 0},
]
HOSTS = {h.name: h for h in lp.load_pool({"LANDING_POOL_HOSTS": json.dumps(ROWS)})}


def write_overlay(root: Path) -> None:
    documents = {
        "lab_hosts": {
            "hosts": [{"name": "n14", "target": "192.0.2.14"}],
            "registry_root_candidates": ["$HOME/fixture-registry"],
        },
        "repos": {
            "plugin_source": "repo-plugin-source",
            "private_data": "repo-private-data",
            "knowledge_base": "repo-knowledge-base",
            "deploy": "repo-deploy",
            "private_data_home_envs": ["TEST_PRIVATE_DATA_HOME"],
            "knowledge_base_home_env": "TEST_KNOWLEDGE_BASE_HOME",
            "beside_root": ["private_data", "knowledge_base"],
        },
        "hygiene_vocab": {
            "vocabulary_rel": "fixture/vocabulary.yaml",
            "lab_vocabulary_rel": "fixture/lab.yaml",
        },
    }
    for name, value in documents.items():
        directory = root / name
        directory.mkdir(parents=True)
        (directory / "overlay.yaml").write_text(yaml.safe_dump(value))
