import json
import os

import unit_agent as agent


RESUME_ATTEMPTS = 2


def _read(path):
    try:
        with open(path, "r", encoding="utf-8") as source:
            data = json.load(source)
    except (OSError, ValueError, UnicodeError):
        return None
    return data if isinstance(data, dict) else None


def asked_model(path):
    model = (_read(path) or {}).get("model")
    return model if isinstance(model, str) and model else None


def load(path, backend_name, directory):
    data = _read(path)
    if data is None or not isinstance(data.get("id"), str) or not data["id"]:
        return None
    if data.get("backend") != backend_name or data.get("directory") != os.fspath(directory):
        return None
    return data["id"]


def save(path, backend_name, directory, identifier, model):
    if not identifier:
        return
    try:
        with open(path, "w", encoding="utf-8", newline="") as output:
            json.dump({"backend": backend_name, "id": identifier,
                       "directory": os.fspath(directory), "model": model}, output)
            output.write("\n")
    except OSError:
        pass


def _lost(status, backend_class, events_path):
    return status != 0 and status != agent.STALLED_EXIT and not backend_class().started(events_path) \
        and backend_class().quota_text(events_path) is None


def resume_or_start(run, identifier, backend_class, events_path, note, label):
    if not identifier:
        return run(None), False
    status = None
    for attempt in range(1, RESUME_ATTEMPTS + 1):
        status = run(identifier)
        if not _lost(status, backend_class, events_path):
            return status, True
        if attempt < RESUME_ATTEMPTS:
            note("{0}: resuming the conversation {1} failed (attempt {2} of {3}); trying again".format(
                label, identifier, attempt, RESUME_ATTEMPTS))
    note("{0}: the conversation {1} could not be resumed; starting a new one".format(label, identifier))
    return run(None), False
