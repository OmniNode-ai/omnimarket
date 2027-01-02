"""HandlerRunNodeTests: one node's tests in a child process that ends at its time limit."""

from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

from omnimarket.nodes.node_integration_test_runner.models.model_run_node_tests import (
    ModelRunNodeTests,
)
from omnimarket.nodes.node_integration_test_runner.models.model_test_runner_request import (
    EnumDIProfile,
)
from omnimarket.nodes.node_integration_test_runner.models.model_test_runner_result import (
    EnumTestRunStatus,
    ModelNodeTestResult,
)

# argv of the child: result file, search path as JSON, test module, node name, profile
CHILD = """
import json, sys
from pathlib import Path
sys.path[:0] = [p for p in json.loads(sys.argv[2]) if p not in sys.path]
from omnimarket.nodes.node_integration_test_runner import pytest_runner as r
result = r.run_here(sys.argv[3], sys.argv[4], r.EnumDIProfile(sys.argv[5]))
Path(sys.argv[1]).write_text(result.model_dump_json())
"""


class HandlerRunNodeTests:
    """Runs one node's tests and returns their counts, or ERROR when the limit is reached."""

    def handle(self, request: ModelRunNodeTests) -> ModelNodeTestResult:
        module = request.mapping.test_module_path
        if module is None or request.dry_run:
            return ModelNodeTestResult(
                node_name=request.mapping.node_name,
                test_module=module or request.mapping.handler_class_path,
                total=0,
                passed=0,
                failed=0,
                errored=0,
                status=EnumTestRunStatus.DRY_RUN
                if module
                else EnumTestRunStatus.SKIPPED,
            )
        return self._run_bounded(
            module, request.mapping.node_name, request.profile, request.timeout_s
        )

    def _run_bounded(
        self, module: str, node_name: str, profile: EnumDIProfile, timeout_s: int
    ) -> ModelNodeTestResult:
        with tempfile.TemporaryDirectory() as tmp_dir:
            result_path = Path(tmp_dir) / "result.json"
            proc = subprocess.Popen(
                [
                    sys.executable,
                    "-c",
                    CHILD,
                    str(result_path),
                    json.dumps(sys.path),
                    module,
                    node_name,
                    profile.value,
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            timed_out = False
            interrupted = False
            try:
                proc.wait(timeout=timeout_s)
            except subprocess.TimeoutExpired:
                timed_out = True
            except KeyboardInterrupt:
                interrupted = True
            finally:
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
            if interrupted:
                raise KeyboardInterrupt
            if not timed_out and result_path.exists():
                return ModelNodeTestResult.model_validate_json(result_path.read_text())
            if timed_out:
                message = f"Test run exceeded timeout of {timeout_s} seconds"
            else:
                message = "Test process ended without a result"
            return ModelNodeTestResult(
                node_name=node_name,
                test_module=module,
                total=0,
                passed=0,
                failed=0,
                errored=1,
                status=EnumTestRunStatus.ERROR,
                error_message=message,
            )
