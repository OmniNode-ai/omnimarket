# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
import pytest
from pydantic import ValidationError

from omnimarket.nodes.node_floor_delegation_effect.handlers.adapter_delegation_routes import (
    routes_script,
)
from omnimarket.nodes.node_floor_delegation_effect.models.model_delegation_routes import (
    ModelRoutesSource,
)


def _runtime(src):
    from tests.nodes.node_floor_delegation_effect.support import RT

    return RT.model_copy(update={"routes": src})


def test_psql_command_script_has_no_docker():
    src = ModelRoutesSource(
        ssh_host_env="LAB_SSH",
        psql_command="psql -h db",
        local_prefix="local-",
        glm_prefix="glm-",
        window_hours=2,
    )
    script = routes_script(_runtime(src))
    assert "docker" not in script
    assert script.splitlines()[1].startswith(
        "psql -h db -X -q -w -v ON_ERROR_STOP=1 -tA"
    )


def test_old_form_still_gives_old_script():
    src = ModelRoutesSource(
        ssh_host_env="LAB_SSH",
        compose_project="lab",
        service="postgres",
        database="projection",
        db_user="reader",
        local_prefix="local-",
        glm_prefix="glm-",
        window_hours=2,
    )
    script = routes_script(_runtime(src))
    assert "docker ps" in script
    assert "docker exec" in script


def test_neither_form_refused_naming_psql_command():
    with pytest.raises(ValidationError, match="psql_command"):
        ModelRoutesSource(
            ssh_host_env="LAB_SSH",
            local_prefix="local-",
            glm_prefix="glm-",
            window_hours=2,
        )
