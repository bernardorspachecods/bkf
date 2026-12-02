from __future__ import annotations

import json
import os
import sys
from collections.abc import Mapping
from typing import TextIO

import bkf_store
import merge_store
import session_tmux


def run(environ: Mapping[str, str] | None = None, stream: TextIO | None = None) -> int:
    env = os.environ if environ is None else environ
    _read_input(stream)
    try:
        if session_tmux.pane_of(env) is None:
            return 0
        window = session_tmux.where(env).window_id
        merge_store.touch_from_hook(bkf_store.store_dir(env), window, env)
    except Exception:
        pass
    return 0


def _read_input(stream: TextIO | None) -> None:
    try:
        json.loads((sys.stdin if stream is None else stream).read())
    except Exception:
        return
