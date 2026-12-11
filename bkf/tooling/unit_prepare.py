import argparse
import math
import os
import signal
import sys
from contextlib import contextmanager

from unit_checkout import launch_declared, prepare_tree
from unit_errors import RunError


_STOP_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)


def _parser():
    parser = argparse.ArgumentParser(prog="unit_prepare")
    subparsers = parser.add_subparsers(dest="area", required=True)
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
    return parser


@contextmanager
def _stop_on_signals():
    previous = {}

    def stop(signum, frame):
        del frame
        for stop_signal in _STOP_SIGNALS:
            signal.signal(stop_signal, signal.SIG_IGN)
        raise SystemExit(128 + signum)

    for signum in _STOP_SIGNALS:
        if signal.getsignal(signum) == signal.SIG_IGN:
            continue
        previous[signum] = signal.signal(signum, stop)
    try:
        yield
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)


def _announce(command):
    print("$ " + command, flush=True)


def _say(line):
    print(line, flush=True)


def main(argv=None):
    parser = _parser()
    args = parser.parse_args(argv)
    if args.area == "launch-declared":
        try:
            return 0 if launch_declared(args.repo) else 3
        except (RunError, OSError) as error:
            print(str(error), file=sys.stderr)
            return 2
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error("--timeout must be a finite number greater than zero")
    try:
        with _stop_on_signals():
            for note in prepare_tree(
                args.run, args.repo, args.tree, args.timeout,
                launch=args.launch, before_command=_announce if args.launch else None,
                announce=_say if args.launch else None,
            ):
                print(note)
    except RunError as error:
        print(str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
