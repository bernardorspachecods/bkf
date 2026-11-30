import argparse
import math
import os
import signal
import sys
from contextlib import contextmanager

from .agent import run_agent
from .engine.checkout import launch_declared, prepare_tree
from .engine.run import RunError
from .gate import run_gate
from .inject import InjectionError, inject_rules
from .quota import wait_for_reset
from .verdict import checked_ok, read_verdict
from .engine.pipeline import main as run_workflow


def _parser():
    parser = argparse.ArgumentParser(prog="harness")
    subparsers = parser.add_subparsers(dest="area", required=True)
    gate_parser = subparsers.add_parser("gate")
    gate_subparsers = gate_parser.add_subparsers(dest="action", required=True)
    run_parser = gate_subparsers.add_parser("run")
    run_parser.add_argument("--cwd", required=True)
    run_parser.add_argument("--timeout", required=True, type=float)
    run_parser.add_argument("--out", required=True)
    run_parser.add_argument("--note", action="append", default=[])
    run_parser.add_argument("commands", nargs=argparse.REMAINDER)
    inject_parser = subparsers.add_parser("inject")
    inject_parser.add_argument("prompt_file")
    verdict_parser = subparsers.add_parser("verdict")
    verdict_subparsers = verdict_parser.add_subparsers(dest="action", required=True)
    read_parser = verdict_subparsers.add_parser("read")
    read_parser.add_argument("file")
    checked_parser = verdict_subparsers.add_parser("checked")
    checked_parser.add_argument("file")
    checked_parser.add_argument("--min", required=True, type=int)
    agent_parser = subparsers.add_parser("agent")
    agent_subparsers = agent_parser.add_subparsers(dest="action", required=True)
    agent_run_parser = agent_subparsers.add_parser("run")
    agent_run_parser.add_argument("--dir", required=True)
    agent_run_parser.add_argument("--prompt", required=True)
    agent_run_parser.add_argument("--out-prefix", required=True)
    agent_run_parser.add_argument("--model", required=True)
    agent_run_parser.add_argument("--effort", required=True)
    agent_run_parser.add_argument("--sandbox", default="workspace-write")
    agent_run_parser.add_argument("--tier")
    agent_run_parser.add_argument("--backend")
    agent_run_parser.add_argument("--web", action="store_true")
    agent_run_parser.add_argument("--bridge-base-file")
    agent_run_parser.add_argument("--bridge-log")
    agent_run_parser.add_argument("--bridge-unit")
    agent_run_parser.add_argument("--bridge-receipt-dir")
    agent_run_parser.add_argument("--bridge-gate-brief")
    prepare_parser = subparsers.add_parser("prepare")
    prepare_parser.add_argument("--run", required=True)
    prepare_parser.add_argument("--repo", required=True)
    prepare_parser.add_argument("--tree", required=True)
    prepare_parser.add_argument(
        "--timeout", type=float,
        default=float(os.environ.get("PLAN_PREPARE_TIMEOUT", "1800")),
    )
    prepare_parser.add_argument("--launch", action="store_true")
    launch_parser = subparsers.add_parser("launch-declared")
    launch_parser.add_argument("--repo", required=True)
    quota_parser = subparsers.add_parser("quota-wait")
    quota_parser.add_argument("text")
    quota_parser.add_argument("--margin", type=int, default=120)
    run_parser = subparsers.add_parser("run")
    run_parser.add_argument("definition_path")
    run_parser.add_argument("arguments", nargs=argparse.REMAINDER)
    return parser


_STOP_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)


@contextmanager
def _stop_on_signals():
    """Turn a stop signal into SystemExit(128 + signal), so the running command's group is ended on the way out.

    The first signal ignores the others, so that a second Ctrl-C cannot cut the cleanup short.
    """
    previous = {}

    def stop(signum, frame):
        del frame
        for stop_signal in _STOP_SIGNALS:
            signal.signal(stop_signal, signal.SIG_IGN)
        raise SystemExit(128 + signum)

    for signum in _STOP_SIGNALS:
        if signal.getsignal(signum) == signal.SIG_IGN:
            # Started with the signal ignored (nohup, a background shell): the run keeps that, as it did before.
            continue
        previous[signum] = signal.signal(signum, stop)
    try:
        yield
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)


def _announce(command):
    # Flushed before the command starts: a slow command must show what runs while it runs.
    print("$ " + command, flush=True)


def main(argv=None):
    parser = _parser()
    args = parser.parse_args(argv)
    if args.area == "quota-wait":
        return wait_for_reset(args.text, args.margin)
    if args.area == "run":
        return run_workflow(args.definition_path, args.arguments)
    if args.area == "launch-declared":
        try:
            return 0 if launch_declared(args.repo) else 3
        except (RunError, OSError) as error:
            print(str(error), file=sys.stderr)
            return 2
    if args.area == "prepare":
        if not math.isfinite(args.timeout) or args.timeout <= 0:
            parser.error("--timeout must be a finite number greater than zero")
        try:
            with _stop_on_signals():
                for note in prepare_tree(
                    args.run, args.repo, args.tree, args.timeout,
                    launch=args.launch, before_command=_announce if args.launch else None,
                ):
                    print(note)
        except RunError as error:
            print(str(error), file=sys.stderr)
            return 1
        return 0
    if args.area == "agent":
        bridge_options = (args.bridge_log, args.bridge_unit)
        if args.bridge_base_file and any(value is None for value in bridge_options):
            parser.error("--bridge-log and --bridge-unit are required with --bridge-base-file")
        if not args.bridge_base_file and any(value is not None for value in bridge_options):
            parser.error("--bridge-log and --bridge-unit require --bridge-base-file")
        if not args.bridge_base_file and (args.bridge_receipt_dir is not None or args.bridge_gate_brief is not None):
            parser.error("--bridge-receipt-dir and --bridge-gate-brief require --bridge-base-file")
        return run_agent(
            args.dir,
            args.prompt,
            args.out_prefix,
            args.model,
            args.effort,
            sandbox=args.sandbox,
            tier=args.tier,
            backend=args.backend,
            web=args.web,
            bridge_base_file=args.bridge_base_file,
            bridge_log=args.bridge_log,
            bridge_unit=args.bridge_unit,
            bridge_receipt_dir=args.bridge_receipt_dir,
            bridge_gate_brief=args.bridge_gate_brief,
        )
    if args.area == "inject":
        try:
            inject_rules(args.prompt_file)
        except InjectionError as error:
            print(str(error), file=sys.stderr)
            return 1
        except OSError as error:
            print("harness: {0}".format(error), file=sys.stderr)
            return 2
        return 0
    if args.area == "verdict":
        if args.action == "read":
            verdict = read_verdict(args.file)
            if verdict is None:
                return 1
            print(verdict)
            return 0
        return 0 if checked_ok(args.file, args.min) else 1
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error("--timeout must be a finite number greater than zero")
    commands = args.commands
    if commands and commands[0] == "--":
        commands = commands[1:]
    try:
        with _stop_on_signals():
            result = run_gate(args.cwd, args.timeout, args.out, commands, args.note)
    except (OSError, ValueError) as error:
        print("harness: {0}".format(error), file=sys.stderr)
        return 2
    return 1 if result["red"] else 0
