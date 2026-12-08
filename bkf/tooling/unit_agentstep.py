from typing import NamedTuple, Optional

import unit_agent as agent
import unit_session


class StepResult(NamedTuple):
    ok: bool
    reason: str
    quota: Optional[str]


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
    identifier = None
    if session is not None and continuation is not None and backend_class is not None:
        identifier = unit_session.load(session, backend, directory)

    def start(resume_id):
        if resume_id is None:
            return agent.run_agent(
                directory, prompt_file, out_prefix, model, effort, sandbox, tier, backend,
                track=session is not None,
            )
        return agent.run_agent(
            directory, continuation, out_prefix, model, effort, sandbox, tier, backend,
            resume_id=resume_id, track=True,
        )

    status, resumed = unit_session.resume_or_start(
        start, identifier, backend_class, events_path, run.note, label,
    )
    if session is not None and backend_class is not None:
        unit_session.save(
            session, backend, directory,
            backend_class().session_id(events_path) or (identifier if resumed else None),
        )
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
