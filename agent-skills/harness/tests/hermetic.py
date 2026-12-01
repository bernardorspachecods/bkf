import atexit
import os
import shutil
import tempfile
from unittest import mock

_TASKS_DIR = tempfile.mkdtemp(prefix="bkf-tasks-test-")
atexit.register(shutil.rmtree, _TASKS_DIR, ignore_errors=True)
os.environ["BKF_TASKS_DIR"] = _TASKS_DIR


def pin_backend(test_case, backend="codex"):
    patcher = mock.patch.dict(os.environ, {"HARNESS_BACKEND": backend})
    patcher.start()
    test_case.addCleanup(patcher.stop)
