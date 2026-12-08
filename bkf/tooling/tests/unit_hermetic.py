import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
from unittest import mock

_STATE_DIR = tempfile.mkdtemp(prefix="bkf-state-test-")
atexit.register(shutil.rmtree, _STATE_DIR, ignore_errors=True)
os.environ["BKF_STATE_DIR"] = _STATE_DIR


def pin_backend(test_case, backend="codex"):
    patcher = mock.patch.dict(os.environ, {"BKF_UNIT_BACKEND": backend})
    patcher.start()
    test_case.addCleanup(patcher.stop)


def run_agent_subprocess(env=None, cwd=None, **kwargs):
    script = "import json, sys, unit_agent; sys.exit(unit_agent.run_agent(**json.loads(sys.argv[1])))"
    return subprocess.run(
        [sys.executable, "-c", script, json.dumps(kwargs)],
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
