from __future__ import annotations

from pathlib import Path


SCRIPT = "bkf/tooling/publish.py"


def say_if_publishable(main_checkout: str | Path) -> None:
    script = Path(main_checkout) / SCRIPT
    if script.is_file():
        print("next: recommend that the user publish bkf. Run it only when they say so, with their words: "
              f'"$(uv tool dir)/bkf-tooling/bin/python3" {script} "<their words>"')
