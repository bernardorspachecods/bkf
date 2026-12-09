import atexit
import os
import shutil
import tempfile

_STATE_DIR = tempfile.mkdtemp(prefix="bkf-state-test-")
atexit.register(shutil.rmtree, _STATE_DIR, ignore_errors=True)
os.environ["BKF_STATE_DIR"] = _STATE_DIR


