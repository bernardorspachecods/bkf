import atexit
import os
import shutil
import tempfile
from unittest import mock

_STATE_DIR = tempfile.mkdtemp(prefix="bkf-state-test-")
atexit.register(shutil.rmtree, _STATE_DIR, ignore_errors=True)
os.environ["BKF_STATE_DIR"] = _STATE_DIR


def pin_backend(test_case, backend="codex"):
    patcher = mock.patch.dict(os.environ, {"BKF_UNIT_BACKEND": backend})
    patcher.start()
    test_case.addCleanup(patcher.stop)

