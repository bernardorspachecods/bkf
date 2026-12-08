import json
import os
from typing import NamedTuple, Optional

import unit_agent as agent


class StepResult(NamedTuple):
    ok: bool
    reason: str
    quota: Optional[str]


RESUME_ATTEMPTS = 2


def _load_session(path, backend, directory):
    try:
        with open(path, "r", encoding="utf-8") as source:
            data = json.load(source)
    except (OSError, ValueError, UnicodeError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("id"), str) or not data["id"]:
        return None
    if data.get("backend") != agent.resolve_backend(backend) or data.get("directory") != os.fspath(directory):
        return None
    return data["id"]


def _save_session(path, backend, directory, backend_class, events_path):
    identifier = backend_class().session_id(events_path)
    if not identifier:
        return
    try:
        with open(path, "w", encoding="utf-8", newline="") as output:
            json.dump({"backend": agent.resolve_backend(backend), "id": identifier,
                       "directory": os.fspath(directory)}, output)
            output.write("\n")
    except OSError:
        pass


def run_agent_step(
    run,
    label,
    directory,
    prompt_file,
    out_prefix,
    model,
    effort,
    sandbox,
    tier,
    reason_when_not_quota,
    backend=None,
    session=None,
    continuation=None,
):
    events_path = out_prefix + ".events.jsonl"
    backend_class = agent.get_backend(backend)
    status = None
    if session is not None and continuation is not None and backend_class is not None:
        identifier = _load_session(session, backend, directory)
        if identifier:
            for attempt in range(1, RESUME_ATTEMPTS + 1):
                status = agent.run_agent(
                    directory, continuation, out_prefix, model, effort, sandbox, tier, backend,
                    resume_id=identifier, track=True,
                )
                lost = status != 0 and status != agent.STALLED_EXIT and not backend_class().started(events_path) \
                    and backend_class().quota_text(events_path) is None
                if not lost:
                    break
                if attempt < RESUME_ATTEMPTS:
                    run.note("{0}: resuming the conversation {1} failed (attempt {2} of {3}); trying again".format(
                        label, identifier, attempt, RESUME_ATTEMPTS))
            if lost:
                run.note("{0}: the conversation {1} could not be resumed; starting a new one".format(label, identifier))
                status = None
    if status is None:
        status = agent.run_agent(
            directory, prompt_file, out_prefix, model, effort, sandbox, tier, backend,
            track=session is not None,
        )
    if session is not None and backend_class is not None:
        _save_session(session, backend, directory, backend_class, events_path)
    if status == 0:
        return StepResult(True, "", None)

    if status == agent.STALLED_EXIT:
        reason = "{0}: STALLED: the agent wrote nothing for {1:g} minutes and was ended (see {2})".format(
            label, agent.stall_seconds() / 60, events_path
        )
        run.note(reason)
        return StepResult(False, reason, None)

    quota = backend_class().quota_text(events_path) if backend_class is not None else None
    if quota is not None:
        quota = quota.rstrip("\r\n")
        run.note("QUOTA: {0}".format(quota))
        return StepResult(
            False,
            "{0}: usage limit reached. QUOTA: {1} (see {2})".format(
                label, quota, events_path
            ),
            quota,
        )
    return StepResult(False, reason_when_not_quota.replace("<exit>", str(status)), None)
