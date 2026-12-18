from pathlib import Path

WAVE_NAMES_FILE = "units.txt"


def is_wave_unit(unit_dir: Path) -> bool:
    return (Path(unit_dir) / WAVE_NAMES_FILE).is_file()
